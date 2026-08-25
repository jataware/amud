# overcooked_lite — two cooks, one tiny kitchen

> *Onions from the crate, chopped at the board, three chopped onions to a
> soup at the stove, soup out the serving window while orders are open.
> The stations run themselves; the whole game is who hauls what where, on a
> floor small enough that the cooks are always in each other's way.*

![The dinner rush](../media/overcooked.gif)

The coordination-density scenario — and the smallest complete example of the
DSL (worth reading first: [`scenarios/overcooked_lite.py`](../../scenarios/overcooked_lite.py)).

## The world

A 7×5 walled kitchen with two interior pillars. Four stations, all fixtures
on POI cells:

| Station | Component config | Does |
|---|---|---|
| crate 🧅 | `ResourceNode("onion")` | infinite-ish onions, `gather` |
| board 🔪 | `Producer(chop)` + `Stockpile` | onion → chopped_onion, every 2.5 s |
| stove 🍲 | `Producer(cook)` + `Stockpile` | 3 chopped_onion → soup |
| window 🪟 | — | `serve` target |

Cooks **Aki** and **Bo**; an `orders` meta entity. The `customers` process
adds an open order every 25 s (max 3 queued).

## Mechanics

Almost everything is pack configuration; the only scenario-local verb is
`serve(window)`, which requires a soup in hand **and an open order** — soup
with no customer is a rejection (`insufficient:open:0<1`), which is the whole
tension: cook ahead or cook to order.

## Goal

`dinner_rush` — serve 3 soups (deadline 420 s).
`build_scenario(seed, orders_to_serve=3)`.

## The solution crew

A pipeline split: **Aki** loops crate → board hauling onions; **Bo** watches
the board and stove states from the center tile, ferries chopped onions
forward, and runs finished soup to the window. Serves 3 in ~73 s.

## What it exercises

Tight-space coordination (two agents constantly crossing paths), multi-stage
production chains through shared stockpiles, order pressure from a sim-clock
process, and how much scenario a page of DSL buys — this is the template to
copy for new scenarios.

## Things to try

- Turn up the heat: `Process("customers", every_ms=12_000, ...)` and see the
  two-cook pipeline saturate.
- One cook only (`runners={"cook-a": ...}`) — the round trips roughly double
  the time to three soups; nice division-of-labor ablation.
- This kitchen is deliberately LLM-sized: two agents, four stations, one goal.
  `python examples/llm_agents.py overcooked_lite` is the cheapest full-loop
  LLM demo in the repo.
