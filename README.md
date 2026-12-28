# oci-capacity-retry

Retries the creation of an Oracle Cloud Always Free Ampere instance until the region has capacity.

- Every 5 minutes, `retry.py` asks Oracle for a `VM.Standard.A1.Flex` instance, 2 OCPU / 12 GB first, then 1 OCPU / 6 GB.
- The instance boots from an existing boot volume.
- When an instance exists, or on an unexpected answer, the workflow opens an issue and disables itself.

All account identifiers are repository secrets. See the `env` block of `.github/workflows/retry.yml` for the list.
