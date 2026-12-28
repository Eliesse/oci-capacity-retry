#!/usr/bin/env python3
"""One round of attempts to create an Always Free Ampere instance from an existing boot volume.

Every identifier comes from the environment, so the repository holds no account
data. Nothing that identifies the account or the instance is printed.

A round tries each size in SIZES, largest first. A smaller instance needs less
room on one host, so it can fit where the larger one does not. The fault domain
is left to Oracle, except when the capacity report names one as available.

Result, written to GITHUB_OUTPUT as `status`:
    created      an instance was launched during this round
    exists       an instance with this name already exists
    no_capacity  Oracle had no room, try again later
    error        unexpected answer, a human has to look

Exit codes: 0 for created, exists and no_capacity, 2 for error.
"""
import argparse
import os
import sys
import time

import oci

SHAPE = "VM.Standard.A1.Flex"
SIZES = ((2, 12), (1, 6))  # (OCPU, memory in GB), both within the Always Free allowance
FAULT_DOMAINS = ("FAULT-DOMAIN-1", "FAULT-DOMAIN-2", "FAULT-DOMAIN-3")
# Oracle answers 429 when two launch requests are less than about a minute apart.
PAUSE_BETWEEN_LAUNCHES = 75
NO_RETRY = oci.retry.NoneRetryStrategy()
MODELS = oci.core.models


def env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"Missing environment variable {name}")
    return value


def set_output(status, detail=""):
    print(f"Result: {status} {detail}".rstrip())
    output_file = os.environ.get("GITHUB_OUTPUT")
    if output_file:
        with open(output_file, "a", encoding="utf-8") as handle:
            handle.write(f"status={status}\ndetail={detail}\n")


def existing_instance(compute, compartment_id, display_name):
    for instance in compute.list_instances(compartment_id, display_name=display_name).data:
        if instance.lifecycle_state not in ("TERMINATED", "TERMINATING"):
            return instance
    return None


def available_fault_domains(compute, compartment_id, availability_domain):
    """Return {(ocpus, memory): [fault domains Oracle reports as available]}."""
    available = {}
    for ocpus, memory in SIZES:
        details = MODELS.CreateComputeCapacityReportDetails(
            compartment_id=compartment_id,
            availability_domain=availability_domain,
            shape_availabilities=[
                MODELS.CreateCapacityReportShapeAvailabilityDetails(
                    instance_shape=SHAPE,
                    fault_domain=fault_domain,
                    instance_shape_config=MODELS.CapacityReportInstanceShapeConfig(
                        ocpus=ocpus, memory_in_gbs=memory
                    ),
                )
                for fault_domain in FAULT_DOMAINS
            ],
        )
        try:
            report = compute.create_compute_capacity_report(details, retry_strategy=NO_RETRY).data
        except oci.exceptions.ServiceError as error:
            print(f"Capacity report {ocpus} OCPU / {memory} GB: failed ({error.status} {error.code})")
            continue
        statuses = {s.fault_domain: s.availability_status for s in report.shape_availabilities}
        print(f"Capacity report {ocpus} OCPU / {memory} GB: {statuses}")
        available[(ocpus, memory)] = [fd for fd, status in statuses.items() if status == "AVAILABLE"]
    return available


def launch(compute, settings, ocpus, memory, fault_domain):
    details = MODELS.LaunchInstanceDetails(
        display_name=settings["instance_name"],
        compartment_id=settings["compartment_id"],
        availability_domain=settings["availability_domain"],
        fault_domain=fault_domain,
        shape=SHAPE,
        shape_config=MODELS.LaunchInstanceShapeConfigDetails(ocpus=ocpus, memory_in_gbs=memory),
        source_details=MODELS.InstanceSourceViaBootVolumeDetails(
            boot_volume_id=settings["boot_volume_id"]
        ),
        create_vnic_details=MODELS.CreateVnicDetails(
            subnet_id=settings["subnet_id"], assign_public_ip=True
        ),
        metadata={"ssh_authorized_keys": settings["ssh_public_key"]},
        is_pv_encryption_in_transit_enabled=True,
    )
    return compute.launch_instance(details, retry_strategy=NO_RETRY).data


def run_round(compute, settings, dry_run):
    if existing_instance(compute, settings["compartment_id"], settings["instance_name"]):
        set_output("exists")
        return 0

    available = available_fault_domains(
        compute, settings["compartment_id"], settings["availability_domain"]
    )
    attempts = []
    for size in SIZES:
        # A fault domain reported as available goes first, then Oracle's own choice.
        attempts += [(size, fault_domain) for fault_domain in available.get(size, [])]
        attempts.append((size, None))

    if dry_run:
        print(f"Dry run: {len(attempts)} launch attempts planned, none sent")
        set_output("no_capacity", "dry run")
        return 0

    for index, ((ocpus, memory), fault_domain) in enumerate(attempts):
        if index:
            time.sleep(PAUSE_BETWEEN_LAUNCHES)
        label = f"{ocpus} OCPU / {memory} GB, fault domain {fault_domain or 'auto'}"
        try:
            try:
                instance = launch(compute, settings, ocpus, memory, fault_domain)
            except oci.exceptions.ServiceError as error:
                if error.status != 429:
                    raise
                # Another client asked less than a minute ago: wait and ask once more.
                print(f"{label}: rate limited, one more try in {PAUSE_BETWEEN_LAUNCHES} s")
                time.sleep(PAUSE_BETWEEN_LAUNCHES)
                instance = launch(compute, settings, ocpus, memory, fault_domain)
        except oci.exceptions.ServiceError as error:
            if error.status == 429:
                print(f"{label}: rate limited again, skipped")
                continue
            if error.status in (500, 502, 503, 504):
                print(f"{label}: no capacity ({error.status} {error.code})")
                continue
            # The message can name account resources: only the codes are printed.
            print(f"{label}: unexpected answer {error.status} {error.code}")
            set_output("error", f"{error.status} {error.code}")
            return 2
        print(f"{label}: launch accepted")
        try:
            oci.wait_until(
                compute,
                compute.get_instance(instance.id),
                "lifecycle_state",
                "RUNNING",
                max_wait_seconds=600,
            )
        except oci.exceptions.MaximumWaitTimeExceeded:
            print("Instance launched, still starting")
        set_output("created", f"{ocpus} OCPU / {memory} GB")
        return 0

    set_output("no_capacity")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="send no launch request")
    args = parser.parse_args()

    config = {
        "user": env("OCI_USER_OCID"),
        "tenancy": env("OCI_TENANCY_OCID"),
        "fingerprint": env("OCI_FINGERPRINT"),
        "region": env("OCI_REGION"),
        "key_content": env("OCI_PRIVATE_KEY"),
    }
    settings = {
        "compartment_id": config["tenancy"],
        "availability_domain": env("OCI_AVAILABILITY_DOMAIN"),
        "boot_volume_id": env("OCI_BOOT_VOLUME_OCID"),
        "subnet_id": env("OCI_SUBNET_OCID"),
        "ssh_public_key": env("SSH_PUBLIC_KEY"),
        "instance_name": env("INSTANCE_NAME"),
    }
    compute = oci.core.ComputeClient(config)
    try:
        return run_round(compute, settings, args.dry_run)
    except oci.exceptions.ServiceError as error:
        print(f"Unexpected answer {error.status} {error.code}")
        set_output("error", f"{error.status} {error.code}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
