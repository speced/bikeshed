from __future__ import annotations

import time

from .. import h, t
from .. import messages as m


# Expose `requests` lazily on module lookup so tests using `mock.patch("bikeshed.lint.brokenLinks.requests...")`
# continue to work while keeping `requests` off CLI startup (ruff TID253).
def __getattr__(name: str) -> t.Any:
    if name == "requests":
        import requests

        globals()["requests"] = requests
        return requests
    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)


def brokenLinks(doc: t.SpecT) -> None:
    """
    Check every external link in the document to make sure it returns a 2XX or 3XX response.
    Auto-skips mailto: links.
    """
    if not doc.md.complainAbout["broken-links"]:
        return

    import logging  # noqa: PLC0415

    import requests

    timeout = doc.md.linkCheckerTimeout

    m.say("Checking links, this may take a while...")
    logging.captureWarnings(True)  # Silence the requests library :/
    startTime = time.time()
    for el in h.findByTag(doc, "a"):
        if time.time() - startTime > timeout.total:
            if not doc.testing:
                # This is the only real non-determinism in the testsuite,
                # and it's KILLING ME. BEGONE, FOUL TEST FAILURE
                m.lint(f"Link checking took longer than {timeout.total} seconds, skipping the rest.")
            break
        href = el.get("href")
        if not href or href[0] == "#":
            # Local link
            continue
        if href.startswith("mailto:"):
            # Can't check mailto links
            continue
        try:
            res = requests.get(href, timeout=timeout.each)
        except requests.exceptions.Timeout:
            m.lint(f"Checking the following link timed out:\n{href}", el=el)
            continue
        except:  # pylint: disable=bare-except
            m.lint(f"The following link caused an error when I tried to request it:\n{href}", el=el)
            continue
        if res.status_code >= 400:
            m.lint(f"Got a {res.status_code} status when fetching the link for:\n{href}", el=el)
    m.say("Done checking links!")
