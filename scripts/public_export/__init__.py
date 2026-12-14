"""public_export - the gates a tree passes before any of it is made public.

One policy (``config/public_export_policy.yaml``) says what is refused; each gate
reads a tree's files and returns findings. A finding names a rule, a path and a
line, never the text that matched. The private repository's own ratchet
(``tests/test_no_secrets_or_dbs.py``) asks the same gates about what is tracked.
"""
