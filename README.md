# oci-capacity-retry

Retries the creation of an Oracle Cloud Always Free Ampere instance until the region has capacity.

- Every 5 minutes, `retry.py` asks Oracle for a `VM.Standard.A1.Flex` instance, 2 OCPU / 12 GB first, then 1 OCPU / 6 GB.
- The instance boots from an existing boot volume.
- When an instance exists, or on an unexpected answer, the workflow opens an issue and disables itself.

All account identifiers are repository secrets. See the `env` block of `.github/workflows/retry.yml` for the list.

## Staying free

| Barrier | Where | Effect |
| --- | --- | --- |
| Quotas | Oracle policy `always-free-only`, copy in `quotas.txt` | Oracle refuses to create anything beyond the Always Free allowance |
| Budget | Oracle budget `always-free-only`, 1 per month | Oracle sends a mail when 0.01 is charged or forecast |
| Guard | `guard.py`, every hour through `guard.yml` | Looks for a charge, an extra resource or a missing barrier, opens an issue |

- It also reports a daily backup of the instances that is more than 30 hours old.
- Expected instances: `INSTANCE_NAME` (A1) and `MICRO_INSTANCE_NAMES` (two E2.1.Micro at most, separated by a space), both secrets.
- The guard stops an extra or oversized instance. On a charge it stops every instance. It never deletes anything.
- `quotas.txt` must match the Oracle policy line for line, otherwise the guard reports it.
- Each run queues the next one after the one-hour wait timer of the `hourly-pause` environment.
- Pause: `gh workflow disable guard.yml`. Resume: `gh workflow enable guard.yml`, then `gh workflow run guard.yml`.
- Test the alert: `gh workflow run guard.yml -f test_alert=true`.
