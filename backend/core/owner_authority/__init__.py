"""The owner authority (Item 6): who may say "the owner asked" or "the owner
approved", and how O+V checks it.

Every module here is protected (``protected_zones.yaml``, zone
``owner_authority``) and closed: it may import only the standard library,
installed packages and other protected modules (``closed_imports``), so no
open file can weaken it by being edited. O+V only verifies; it never signs.
"""
