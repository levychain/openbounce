"""Domain and local-part lists used to flag risky addresses.

The disposable list ships with the package (data/disposable_domains.txt,
from github.com/disposable-email-domains, CC0). `openbounce update-lists`
writes a fresh copy to ~/.config/openbounce/disposable_domains.txt, which is
loaded on top of the bundled one. OPENBOUNCE_DISPOSABLE_FILE adds another file.
"""

from __future__ import annotations

import os
from functools import lru_cache
from importlib import resources
from pathlib import Path
from typing import Optional

ROLE_LOCAL_PARTS = frozenset(
    """
    abuse accounts admin administrator billing careers contact customerservice
    dev devnull enquiries feedback finance help hello hostmaster hr info
    inquiries invoices jobs legal mail mailer-daemon marketing media news
    newsletter no-reply noc noreply office orders postmaster press privacy
    root sales security service spam support sysadmin team webmaster
    """.split()
)

_FREE_BASE = """
    gmail.com googlemail.com yahoo.com ymail.com rocketmail.com outlook.com
    hotmail.com live.com msn.com aol.com icloud.com me.com mac.com proton.me
    protonmail.com pm.me gmx.com gmx.de gmx.net gmx.at gmx.ch mail.com
    yandex.com yandex.ru zoho.com fastmail.com hey.com tutanota.com tuta.io
    web.de t-online.de freenet.de qq.com 163.com 126.com naver.com daum.net
    mail.ru bk.ru inbox.ru list.ru walla.co.il libero.it virgilio.it orange.fr
    wanadoo.fr free.fr laposte.net sfr.fr seznam.cz wp.pl o2.pl interia.pl
    bol.com.br uol.com.br terra.com.br rediffmail.com comcast.net verizon.net
    att.net sbcglobal.net bellsouth.net cox.net charter.net btinternet.com
    sky.com virginmedia.com shaw.ca rogers.com sympatico.ca bigpond.com
    optusnet.com.au xtra.co.nz
""".split()
# Country variants of the big providers (yahoo.com.br, hotmail.co.uk, outlook.com.au...).
_COUNTRY = "co.uk co.jp co.in co.id co.kr co.nz co.za co.il com.br com.mx com.ar com.au com.tr com.sg com.hk com.tw com.my com.ph com.vn fr de es it nl be ch at se no dk fi pl pt ie ca in jp gr ru cz hu ro sk".split()
FREE_PROVIDERS = frozenset(
    _FREE_BASE
    + [f"{p}.{c}" for p in ("yahoo", "hotmail", "outlook", "live", "msn", "aol", "ymail") for c in _COUNTRY]
)

# Domains we compare against when suggesting a typo fix (gmail.con -> gmail.com).
TYPO_TARGETS = (
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com",
    "aol.com", "live.com", "msn.com", "proton.me", "protonmail.com",
    "googlemail.com", "comcast.net", "verizon.net", "sbcglobal.net",
)

USER_LIST = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "openbounce" / "disposable_domains.txt"


@lru_cache(maxsize=1)
def disposable_domains() -> frozenset[str]:
    text = resources.files("openbounce.data").joinpath("disposable_domains.txt").read_text(encoding="utf-8")
    domains = {_clean(line) for line in text.splitlines()}
    for extra in (str(USER_LIST), os.environ.get("OPENBOUNCE_DISPOSABLE_FILE")):
        if extra and os.path.exists(extra):
            with open(extra, encoding="utf-8") as fh:
                domains |= {_clean(line) for line in fh}
    domains.discard("")
    return frozenset(domains)


def _clean(line: str) -> str:
    return line.split("#", 1)[0].strip().lower()


def is_disposable(domain: str) -> bool:
    domains = disposable_domains()
    parts = domain.lower().split(".")
    # Match the domain itself and any parent (e.g. foo.mailinator.com).
    return any(".".join(parts[i:]) in domains for i in range(len(parts) - 1))


def is_role(local_part: str) -> bool:
    base = local_part.lower().split("+", 1)[0]
    return base in ROLE_LOCAL_PARTS


def is_free(domain: str) -> bool:
    return domain.lower() in FREE_PROVIDERS


# Real, busy domains that sit one or two letters from a provider.
NOT_TYPOS = frozenset("email.com cloud.com mail.com gmx.com live.com msn.com mac.com me.com".split())


def suggest(local: str, domain: str) -> Optional[str]:
    """A likely typo fix for the domain, or None. Deliberately conservative."""
    d = domain.lower()
    if d in FREE_PROVIDERS or d in TYPO_TARGETS or d in NOT_TYPOS:
        return None
    best, best_dist = None, 99
    for target in TYPO_TARGETS:
        t_name, _, t_tld = target.partition(".")
        d_name, _, d_tld = d.partition(".")
        # Same provider on a real country TLD (yahoo.ca, hotmail.com.br): not a typo.
        if d_name == t_name and d_tld != t_tld and (len(d_tld) == 2 or d_tld.startswith(t_tld + ".")):
            continue
        # Short names collide with real companies (ge.com, gm.com, aon.com).
        if len(d_name) < 4:
            continue
        dist = _distance(d, target)
        limit = 1 if len(d_name) < 6 else 2
        if dist <= limit and dist < best_dist:
            best, best_dist = target, dist
    return f"{local}@{best}" if best else None


def _distance(a: str, b: str) -> int:
    """Damerau-Levenshtein (optimal string alignment): swaps like gmial count as 1."""
    prev2: list[int] = []
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
    return prev[-1]
