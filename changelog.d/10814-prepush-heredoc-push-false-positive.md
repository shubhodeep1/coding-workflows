<!-- changelog: fixed -->
- **The pre-push test gate no longer treats a heredoc commit message that mentions a push as a push.** A `git commit -F - <<'EOF'` whose message names `git push` now goes through without a stamp prompt.

The `PreToolUse` hook in `.claude/hooks/prepush_affected_tests.py` has a fallback check for pushes the Git parser does not recognise. That check ran over the raw command, heredoc bodies included, so a commit message or a `cat <<EOF > file` body that mentioned a push was read as a push of `HEAD`. With no stamp, the hook asked, and in Auto mode it denied the command, so the commit never ran. The fallback now drops heredoc bodies that Bash passes on as data before it looks. Pushes a heredoc actually runs (`bash <<'EOF'`, `cat <<'EOF' | sh`, a command substitution in an unquoted heredoc) are still checked.

What this means for interactive sessions: commit with a heredoc message as usual. No need to move the message to a file to get past the gate. Consumer repos get the fixed hook on the next `@stable` sync.
