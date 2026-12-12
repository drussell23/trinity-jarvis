"""
apple_mail - the Mac's Mail app: its accounts, its unread mail, and sending.

WHY
---
Mail.app holds every mail account the user added to macOS (iCloud, Exchange,
IMAP, and Gmail when added there). JARVIS reached it only by SIGHT -- open
the app, screenshot, read -- as the last resort after the Gmail API.

WHAT
----
Mail's own scripting interface, through the one JXA runner
(``backend.system.jxa``: everything from outside is an argument, never script
text; spawned off the loop; bounded):

* :func:`accounts` -- each enabled account: its name and addresses.
* :func:`unread` -- the newest unread messages across every inbox, each with
  its RFC 5322 ``Message-ID`` so a message read through two accounts (Gmail
  added to Mail as well) is recognised as one (``core.personal_accounts``).
* :func:`deliver` -- one message, from the address given (else Mail's own
  default). Its one caller, ``core.personal_accounts.send_mail``, sends only
  the message the user approved, signed, and never twice
  (``core.outbound_message``).

Mail is brought up hidden when it is not running (``open -g -j``), so asking
it something never puts a window on the user's screen. macOS asks the user
once whether JARVIS may control Mail (Automation); a refusal is said as such.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional

from backend.system.jxa import NOT_ALLOWED, run_jxa

logger = logging.getLogger(__name__)

APP = "Mail"
_KEY = "jxa:Mail"

_ACCOUNTS_SCRIPT = """
function run(argv) {
  var mail = Application('Mail');
  return JSON.stringify(mail.accounts().filter(function (a) {
    try { return a.enabled(); } catch (e) { return true; }
  }).map(function (a) {
    var full = '';
    try { full = a.fullName(); } catch (e) {}
    return {name: a.name(), addresses: a.emailAddresses(), user_name: full};
  }));
}
"""

#: argv[0] = how many messages, argv[1] = how many characters of each body.
_UNREAD_SCRIPT = """
function run(argv) {
  var mail = Application('Mail');
  var limit = parseInt(argv[0], 10), preview = parseInt(argv[1], 10);
  var found = [];
  mail.accounts().forEach(function (account) {
    var boxes;
    try { boxes = account.mailboxes(); } catch (e) { return; }
    boxes.forEach(function (box) {
      var name = '';
      try { name = box.name(); } catch (e) { return; }
      if (name.toLowerCase() !== 'inbox') { return; }
      var msgs = box.messages.whose({readStatus: false});
      var n = 0;
      try { n = msgs.length; } catch (e) { return; }
      if (!n) { return; }
      var dates = msgs.dateReceived();
      for (var i = 0; i < n; i++) { found.push({m: msgs[i], d: dates[i], account: account.name()}); }
    });
  });
  found.sort(function (a, b) { return b.d - a.d; });
  return JSON.stringify(found.slice(0, limit).map(function (f) {
    var m = f.m, body = '';
    try { body = (m.content() || '').slice(0, preview); } catch (e) {}
    var to = [];
    try { to = m.toRecipients().map(function (r) { return r.address(); }); } catch (e) {}
    return {id: String(m.id()), message_id: m.messageId(), subject: m.subject(), from: m.sender(),
            to: to.join(', '), date: f.d.toISOString(), snippet: body, account: f.account};
  }));
}
"""

#: argv: to (comma-separated), subject, body, sender ("" = Mail's default).
_SEND_SCRIPT = """
function run(argv) {
  var mail = Application('Mail');
  var props = {subject: argv[1], content: argv[2], visible: false};
  if (argv[3]) { props.sender = argv[3]; }
  var msg = mail.OutgoingMessage(props);
  mail.outgoingMessages.push(msg);
  argv[0].split(',').map(function (s) { return s.trim(); }).filter(Boolean).forEach(function (addr) {
    msg.toRecipients.push(mail.Recipient({address: addr}));
  });
  var sent = msg.send();
  return JSON.stringify({sent: sent !== false});
}
"""


def _preview_chars() -> int:
    try:
        return max(0, int(os.environ.get("JARVIS_MAIL_PREVIEW_CHARS", "") or 280))
    except ValueError:
        return 280


def _refusal(status: str, error: str) -> str:
    if status == NOT_ALLOWED:
        return ("JARVIS is not allowed to control Mail (System Settings > Privacy & Security > "
                "Automation: allow Mail for the app JARVIS runs in)")
    return f"Mail did not answer: {error or status}"


async def _running() -> bool:
    """Mail is running, brought up hidden if it was not -- no window shown."""
    from backend.core.adaptive_poll import until
    from backend.core.bounded_subprocess import run_bounded_async
    from backend.ghost_hands.running_apps import pid_for
    from backend.system.jxa import budget_s

    if pid_for(APP):
        return True
    launched = await run_bounded_async(["open", "-g", "-j", "-a", APP], timeout=budget_s(), key="open:Mail")
    if launched is None or launched.returncode != 0:
        return False

    async def up() -> Optional[int]:
        return pid_for(APP)

    return bool(await until(up, budget_s=budget_s(), first_pause_s=0.1))


async def accounts() -> Dict[str, Any]:
    """Mail's enabled accounts. NEVER raises."""
    if not await _running():
        return {"error": "Mail could not be started", "accounts": []}
    result = await run_jxa(_ACCOUNTS_SCRIPT, key=_KEY)
    if not result.ok:
        return {"error": _refusal(result.status, result.error), "status": result.status, "accounts": []}
    return {"accounts": list(result.value or [])}


async def unread(limit: int) -> Dict[str, Any]:
    """The *limit* newest unread messages across every account's inbox."""
    if not await _running():
        return {"error": "Mail could not be started", "emails": []}
    result = await run_jxa(_UNREAD_SCRIPT, max(1, int(limit)), _preview_chars(), key=_KEY)
    if not result.ok:
        return {"error": _refusal(result.status, result.error), "status": result.status, "emails": []}
    emails: List[Dict[str, Any]] = list(result.value or [])
    return {"emails": emails, "count": len(emails)}


async def deliver(to: str, subject: str, body: str, *, sender: str = "") -> Dict[str, Any]:
    """Hand one message to Mail to send, exactly as given. The ONE caller is
    ``core.personal_accounts.send_mail``, which sends only a message this
    command may send (approved, signed, once: ``core.outbound_message``).
    NEVER raises."""
    if not await _running():
        return {"error": "Mail could not be started", "sent": False}
    result = await run_jxa(_SEND_SCRIPT, to, subject, body, sender, key=_KEY)
    if not result.ok:
        return {"error": _refusal(result.status, result.error), "sent": False}
    if not (result.value or {}).get("sent"):
        return {"error": "Mail did not send it", "sent": False}
    return {"sent": True}


__all__ = ["APP", "accounts", "deliver", "unread"]
