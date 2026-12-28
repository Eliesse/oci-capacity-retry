#!/usr/bin/env python3
"""Hourly check that the Oracle account stays within the Always Free allowance.

The quotas of quotas.txt are what prevents a charge. This script is the net below
them: it looks for a charge, for anything outside the allowance, and for a missing
barrier. It stops instances when they are, or may be, what costs money. It never
deletes anything, because a deleted volume is lost data.

The repository is public: nothing that identifies the account is printed.

Written to GITHUB_OUTPUT: `codes`, the problems found, and `stopped`, how many
instances were told to stop. Exit codes: 0 when the checks ran, 1 when one could not.
"""
import argparse
import datetime as dt
import os
import pathlib
import sys

import oci

FREE_SHAPE = "VM.Standard.A1.Flex"
FREE_OCPUS, FREE_MEMORY_GB = 2, 12
FREE_MICRO_SHAPE = "VM.Standard.E2.1.Micro"  # two of them are free, each expected by name
FREE_VOLUME_GB, FREE_VPUS, FREE_BACKUPS = 200, 10, 5
WARN_GB = 195  # the old disk and two micro instances take 194 GB
# Long enough for late cost data, short enough to go quiet once the cause is fixed.
COST_WINDOW_DAYS = 3
BACKUP_BUCKET, BACKUP_MAX_HOURS = "vm-backups", 30  # daily backups, a few hours of slack
GONE = {"TERMINATED", "TERMINATING", "DELETED", "DELETING", "FAULTY"}
# Free resource types, or types checked one by one below. Any other type is reported.
KNOWN_TYPES = {
    "app", "bucket", "bootvolume", "bootvolumebackup", "budget", "compartment", "consolehistory", "customerdnszone",
    "dhcpoptions", "dnsresolver", "dnsview", "drg", "group", "identityprovider", "instance", "internetgateway",
    "natgateway", "networksecuritygroup", "policy", "privateip", "publicip", "quota", "routetable", "securitylist",
    "servicegateway", "subnet", "tagdefault", "tagnamespace", "user", "vcn", "vnic", "volume", "volumebackup",
}
STOPS_EVERYTHING = {"charge"}


def judge_instances(instances, expected_name, micro_names=()):
    """Return the instances that do not fit in the allowance. The expected one is served first."""
    extra, ocpus, memory, micros = [], 0, 0, set()
    for instance in sorted(instances, key=lambda i: i.display_name != expected_name):
        if instance.shape == FREE_MICRO_SHAPE and instance.display_name in set(micro_names) - micros:
            micros.add(instance.display_name)
            continue
        config = instance.shape_config
        fits = (
            instance.display_name == expected_name
            and instance.shape == FREE_SHAPE
            and ocpus + config.ocpus <= FREE_OCPUS
            and memory + config.memory_in_gbs <= FREE_MEMORY_GB
        )
        if fits:
            ocpus, memory = ocpus + config.ocpus, memory + config.memory_in_gbs
        else:
            extra.append(instance)
    return extra


def judge_storage(volumes, backup_count):
    codes = set()
    total = sum(volume.size_in_gbs for volume in volumes)
    if total > FREE_VOLUME_GB or any((volume.vpus_per_gb or 0) > FREE_VPUS for volume in volumes):
        codes.add("storage-over")
    elif total >= WARN_GB:
        codes.add("storage-near")
    if backup_count > FREE_BACKUPS:
        codes.add("backups-over")
    elif backup_count == FREE_BACKUPS - 1:
        codes.add("backups-near")
    return codes


def judge_types(resources):
    return {r.resource_type for r in resources
            if r.resource_type.lower() not in KNOWN_TYPES and (r.lifecycle_state or "").upper() not in GONE}


def expected_quotas():
    text = pathlib.Path(__file__).with_name("quotas.txt").read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip()]


def to_stop(codes, instances, extra):
    """A charge with no known cause stops every instance: one hour offline costs less than a surprise."""
    targets = instances if codes & STOPS_EVERYTHING else extra
    return [i for i in targets if i.lifecycle_state in ("RUNNING", "STARTING", "PROVISIONING")]


class Account:
    def __init__(self, config):
        options = {"retry_strategy": oci.retry.DEFAULT_RETRY_STRATEGY, "timeout": (10, 30)}
        self.tenancy = config["tenancy"]
        self.compute = oci.core.ComputeClient(config, **options)
        self.storage = oci.core.BlockstorageClient(config, **options)
        self.identity = oci.identity.IdentityClient(config, **options)
        self.usage = oci.usage_api.UsageapiClient(config, **options)
        self.quotas = oci.limits.QuotasClient(config, **options)
        self.budgets = oci.budget.BudgetClient(config, **options)
        self.dns = oci.dns.DnsClient(config, **options)
        self.objects = oci.object_storage.ObjectStorageClient(config, **options)
        self.search = oci.resource_search.ResourceSearchClient(config, **options)
        self.compartments = [self.tenancy] + [c.id for c in self.all(
            self.identity.list_compartments, self.tenancy, compartment_id_in_subtree=True, access_level="ANY")
            if c.lifecycle_state == "ACTIVE"]

    @staticmethod
    def all(call, *args, **kwargs):
        return oci.pagination.list_call_get_all_results(call, *args, **kwargs).data

    def everywhere(self, call, **kwargs):
        found = [item for c in self.compartments for item in self.all(call, compartment_id=c, **kwargs)]
        return [item for item in found if item.lifecycle_state not in GONE]

    def cost(self):
        today = dt.datetime.now(dt.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        details = oci.usage_api.models.RequestSummarizedUsagesDetails(
            tenant_id=self.tenancy, granularity="DAILY", query_type="COST",
            time_usage_started=today - dt.timedelta(days=COST_WINDOW_DAYS - 1),
            time_usage_ended=today + dt.timedelta(days=1))
        rows = self.all(self.usage.request_summarized_usages, details)
        rows = getattr(rows, "items", rows)
        return sum(max(0, row.computed_amount or 0) for row in rows)

    def quota_in_place(self):
        for policy in self.all(self.quotas.list_quotas, self.tenancy):
            if self.quotas.get_quota(policy.id).data.statements == expected_quotas():
                return True
        return False

    def budget_in_place(self):
        return any(
            rule.type == "ACTUAL" and rule.recipients and rule.lifecycle_state == "ACTIVE"
            for budget in self.all(self.budgets.list_budgets, self.tenancy)
            for rule in self.all(self.budgets.list_alert_rules, budget.id))

    def public_zones(self):
        """Public DNS zones are billed. They share their resource type with the free private zones of a network."""
        return self.everywhere(self.dns.list_zones, scope="GLOBAL")

    def late_backups(self, names):
        """Oracle may reclaim an idle free instance: its last backup must always be recent."""
        namespace = self.objects.get_namespace().data
        limit = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=BACKUP_MAX_HOURS)
        late = []
        for name in names:
            found = self.objects.list_objects(namespace, BACKUP_BUCKET, prefix=f"{name}/", fields="name,timeModified").data.objects
            if not any(item.time_modified > limit for item in found):
                late.append(name)
        return late

    def resources(self):
        query = oci.resource_search.models.StructuredSearchDetails(query="query all resources", type="Structured")
        return self.all(self.search.search_resources, query)


def inspect(account, expected_name, micro_names=(), backups=()):
    codes, instances, extra = set(), [], []

    def check(label, action):
        try:
            action()
            print(f"{label}: checked")
        except Exception as error:  # one failed check must not hide the others
            # The message can name account resources: only the kind of error is printed.
            print(f"{label}: could not check ({type(error).__name__} {getattr(error, 'status', '')})")
            codes.add("check-failed")

    def compute():
        instances.extend(account.everywhere(account.compute.list_instances))
        extra.extend(judge_instances(instances, expected_name, micro_names))
        if extra:
            codes.add("instance-extra")

    def storage():
        volumes = account.everywhere(account.storage.list_volumes)
        volumes += account.everywhere(account.storage.list_boot_volumes)
        backups = account.everywhere(account.storage.list_volume_backups)
        backups += account.everywhere(account.storage.list_boot_volume_backups)
        codes.update(judge_storage(volumes, len(backups)))

    def cost():
        if account.cost() > 0:
            codes.add("charge")

    def types():
        unknown = judge_types(account.resources())
        if unknown:
            print(f"Resource types outside the list: {sorted(unknown)}")
            codes.add("resource-unknown")
        if account.public_zones():
            print("A public DNS zone exists")
            codes.add("resource-unknown")

    check("Instances", compute)
    check("Storage", storage)
    check("Cost", cost)
    check("Resource types", types)
    check("Quotas", lambda: account.quota_in_place() or codes.add("quota-missing"))
    check("Backups", lambda: account.late_backups(backups) and codes.add("backup-late"))
    check("Budget", lambda: account.budget_in_place() or codes.add("budget-missing"))
    return codes, instances, extra


def stop(account, targets, codes, dry_run):
    stopped = 0
    for instance in targets:
        if dry_run:
            print("Dry run: one instance would be stopped")
            continue
        try:
            # SOFTSTOP lets the databases close cleanly. Oracle forces the stop after 15 minutes.
            account.compute.instance_action(instance.id, "SOFTSTOP")
            stopped += 1
        except oci.exceptions.ServiceError as error:
            print(f"Stop refused: {error.status} {error.code}")
            codes.add("stop-failed")
    return stopped


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="report only, stop nothing")
    args = parser.parse_args()
    names = {"user": "OCI_USER_OCID", "tenancy": "OCI_TENANCY_OCID", "fingerprint": "OCI_FINGERPRINT",
             "region": "OCI_REGION", "key_content": "OCI_PRIVATE_KEY"}
    missing = [name for name in [*names.values(), "INSTANCE_NAME"] if not os.environ.get(name, "").strip()]
    if missing:
        sys.exit(f"Missing environment variables: {', '.join(missing)}")
    account = Account({key: os.environ[name].strip() for key, name in names.items()})

    codes, instances, extra = inspect(
        account, os.environ["INSTANCE_NAME"].strip(), os.environ.get("MICRO_INSTANCE_NAMES", "").split()[:2],
        os.environ.get("BACKUPS", "").split())
    stopped = stop(account, to_stop(codes, instances, extra), codes, args.dry_run)
    print(f"Result: {' '.join(sorted(codes)) or 'nothing to report'}, {stopped} instance(s) stopped")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
            handle.write(f"codes={' '.join(sorted(codes))}\nstopped={stopped}\n")
    return 1 if "check-failed" in codes else 0


if __name__ == "__main__":
    sys.exit(main())
