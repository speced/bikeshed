from __future__ import annotations

import os

import requests

from .. import messages as m


def update(path: str, dryRun: bool = False) -> set[str] | None:
    try:
        m.say("Downloading link defaults...")
        response = requests.get(
            "https://raw.githubusercontent.com/speced/bikeshed-data/main/source/link-defaults.infotree",
            timeout=5,
        )
        response.raise_for_status()
        data = response.text
    except requests.RequestException as e:
        m.die(f"Couldn't download link defaults data.\n{e}")
        return None

    filePath = os.path.join(path, "link-defaults.infotree")

    if not dryRun:
        try:
            with open(filePath, "w", encoding="utf-8") as f:
                f.write(data)
        except OSError as e:
            m.die(f"Couldn't save link-defaults database to disk.\n{e}")
            return None
    m.say("Success!")
    return {filePath}
