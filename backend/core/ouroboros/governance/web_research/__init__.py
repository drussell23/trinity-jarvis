"""Governed web research for O+V (operator spec 2026-12-07).

``policy`` reads the ``web_research`` section; ``guard`` is the only way to
the network (https, allowlist, public address, every redirect hop);
``cache`` keeps pages (0600, ETag); ``canary`` says when a search backend
stops answering in a shape it can read; ``releases`` is Tier 0 (PyPI JSON,
then GitHub Releases); ``research`` puts them together for the tools and
taints the op that read the result.
"""
from __future__ import annotations
