"""Does it help a model to be told what a table has most of?

    PYTHONPATH=src python benchmarks/eval/tables.py --model ollama:qwen3-vl:4b-instruct

Made-up tables of four to eight rows, and "open the one with the most ...": the
model's first answer, once as Glidepath asks it and once without the line
that code worked out (`ranked` in src/glidepath/brain/steps.py). Nothing is
opened or pressed. The tables are in no task of the evaluation.
"""

from __future__ import annotations

import argparse
import asyncio
import random
import time

from glidepath.brain import steps
from glidepath.elements import parse_table
from glidepath.providers import get_provider

NAMES = "Alder Beacon Cobalt Dorset Elbe Falcon Garnet Hudson Ivory Juno Kestrel Linden".split()
KINDS = [
    ("Depot", "Pallets waiting", "", "open the depot with the {} pallets waiting", ("most", "fewest")),
    ("Route", "Minutes late", "", "open the route with the {} minutes late", ("most", "fewest")),
    ("Store", "Orders today", "", "open the page of the store that has the {} orders today", ("highest number of", "lowest number of")),
    ("Supplier", "Price per box", " euros", "open the {} supplier", ("most expensive", "cheapest")),
]  # fmt: skip


def grid(rows: list[tuple[str, str]]):
    """As Windows gives a table: a cell for the row, the cells in it, and the link in the first."""
    els = []
    for r, row in enumerate(rows):
        y = 200 + 30 * r
        els.append(dict(role="cell", x=90, y=y, w=600, h=20))
        els += [dict(role="cell", title=text, x=90 + 150 * c, y=y, w=140, h=20) for c, text in enumerate(row)]
        if r:
            els.append(dict(role="link", title=row[0], x=92, y=y, w=50, h=20))
    els = [dict(e, n=n) for n, e in enumerate(els, 1)]
    return parse_table(dict(table="t1", frame_seq=1, frame=[1024, 768], window="List - Edge", elements=els))


async def first_press(provider, task: str, table) -> str:
    out = steps.stream(
        provider,
        steps.messages(task, table),
        table,
        1024,
        768,
        log=lambda **_: None,
        tell=lambda *_: None,
        task=task,
    )
    said = [line.strip() async for line in out]
    pressed = [line for line in said if line.startswith("press #")]
    return table.elements[int(pressed[0].split("#")[1])]["title"] if pressed else " ".join(said)[:70]


async def run(model: str, count: int, seed: int) -> None:
    provider, rng, ranked = get_provider(model), random.Random(seed), steps.ranked
    right = {"without": 0, "with": 0}
    for i in range(count):
        kind, column, unit, ask, words = KINDS[i % len(KINDS)]
        size, low = rng.randint(4, 8), rng.randint(20, 400)
        names, numbers = rng.sample(NAMES, size), rng.sample(range(low, low + 40), size)
        most = rng.random() < 0.5
        want = names[numbers.index((max if most else min)(numbers))]
        task = ask.format(words[0] if most else words[1])
        table = grid([(kind, column), *((n, f"{x}{unit}") for n, x in zip(names, numbers, strict=True))])
        for how in right:
            steps.ranked = ranked if how == "with" else lambda *_: ""
            began = time.monotonic()
            got = await first_press(provider, task, table)
            right[how] += got == want
            print(
                f"{how:7} {'ok  ' if got == want else 'FAIL'} {time.monotonic() - began:5.1f} s  {want}: {got}  | {task}"
            )
    print(f"right: {right['without']} of {count} without the line, {right['with']} of {count} with it")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--model", default="ollama:qwen3-vl:4b-instruct")
    p.add_argument("--count", type=int, default=14)
    p.add_argument("--seed", type=int, default=77)
    a = p.parse_args()
    asyncio.run(run(a.model, a.count, a.seed))
