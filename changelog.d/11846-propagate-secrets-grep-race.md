<!-- changelog: fixed -->
- **The weekly consumer secret backfill can no longer overwrite a secret that a consumer already has.** `scripts/propagate_consumer_secrets.sh` could now and then read a secret name as missing although it was in the consumer's list.

The script piped the list of names into `grep -q` under `pipefail`. When `grep` stopped at its match before the whole list was written, the pipe failed and the name counted as absent. With `PROPAGATE_ONLY_MISSING=true` the script then replaced the consumer's own value. The registry check and the check after writing had the same weakness. All three now use a here-string, which has no such race.

What this means for operators: nothing to do. The same fault also failed `tests/test_propagate_consumer_secrets.py` at random in final CI.
