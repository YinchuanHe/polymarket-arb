"""Trial 24: the video's genetic search for a formula of the 31 features, and its bets at real prices. See PLAN_GP.txt.

    python research/gp15/gp.py WORKDIR [SEEDS_A SEEDS_B POPULATION GENERATIONS]
"""
import json
import random
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import features  # noqa: E402
from backtest import clustered, entry, fee  # noqa: E402

COINS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT")
ARITY = {"add": 2, "sub": 2, "mul": 2, "div": 2, "sin": 1, "cos": 1, "tanh": 1, "abs": 1, "neg": 1}
MAX_NODES, ELITES, TOURNAMENT, CROSS, MUTATE, PER_NODE = 40, 5, 5, 0.6, 0.85, 0.05
WIN, LOSE = 4.75, 5.0
DAY, LIFE, WINDOW = 86400, 50 * 86400, 365 * 86400
BAD = -1e9
DATA = {}


# ---- formulas ----------------------------------------------------------------------------------------------------

def leaf(rng):
    return ("x", rng.randrange(len(features.NAMES))) if rng.random() < 0.8 else ("c", round(rng.uniform(-2, 2), 2))


def grow(rng, depth):
    if depth == 0 or rng.random() < 0.25:
        return leaf(rng)
    name = rng.choice(list(ARITY))
    return (name, *(grow(rng, depth - 1) for _ in range(ARITY[name])))


def size(tree):
    return 1 if tree[0] in ("x", "c") else 1 + sum(size(child) for child in tree[1:])


def paths(tree, here=()):
    yield here
    if tree[0] not in ("x", "c"):
        for i, child in enumerate(tree[1:], 1):
            yield from paths(child, here + (i,))


def at(tree, path):
    for i in path:
        tree = tree[i]
    return tree


def put(tree, path, new):
    if not path:
        return new
    return tree[:path[0]] + (put(tree[path[0]], path[1:], new),) + tree[path[0] + 1:]


def cross(rng, a, b):
    return put(a, rng.choice(list(paths(a))), at(b, rng.choice(list(paths(b)))))


def mutate(rng, tree):
    kind = rng.random()
    if kind < 0.1:
        return grow(rng, rng.randint(2, 5))  # a new tree
    path = rng.choice(list(paths(tree)))
    if kind < 0.55:
        return put(tree, path, grow(rng, rng.randint(1, 3)))  # a subtree
    node = at(tree, path)  # a node
    if node[0] in ("x", "c"):
        return put(tree, path, leaf(rng))
    same = [name for name, arity in ARITY.items() if arity == ARITY[node[0]] and name != node[0]]
    return put(tree, path, (rng.choice(same), *node[1:]))


def values(tree, x):
    kind = tree[0]
    if kind == "x":
        return x[:, tree[1]]
    if kind == "c":
        return np.full(len(x), tree[1])
    a = values(tree[1], x)
    if kind == "sin":
        return np.sin(a)
    if kind == "cos":
        return np.cos(a)
    if kind == "tanh":
        return np.tanh(a)
    if kind == "abs":
        return np.abs(a)
    if kind == "neg":
        return -a
    b = values(tree[2], x)
    if kind == "add":
        return a + b
    if kind == "sub":
        return a - b
    if kind == "mul":
        return a * b
    return a / np.where(np.abs(b) > 1e-6, b, np.where(b < 0, -1e-6, 1e-6))


def factor(tree, x):
    with np.errstate(all="ignore"):
        return np.nan_to_num(values(tree, x), nan=0.0, posinf=1e12, neginf=-1e12)


def text(tree):
    kind = tree[0]
    if kind == "x":
        return features.NAMES[tree[1]]
    if kind == "c":
        return f"{tree[1]:g}"
    if ARITY[kind] == 1:
        return f"-({text(tree[1])})" if kind == "neg" else f"{kind}({text(tree[1])})"
    return f"({text(tree[1])} {dict(add='+', sub='-', mul='*', div='/')[kind]} {text(tree[2])})"


# ---- scoring -----------------------------------------------------------------------------------------------------

def cuts(f):
    return np.quantile(f, [0.03, 0.97])


def pnl(f, low, high, pay_up, pay_down):
    """Profit of each bet in time order: Up above high, Down below low; bets without a price are not placed."""
    out = np.where(f > high, pay_up, np.where(f < low, pay_down, np.nan))
    return out[np.isfinite(out)]


def score(f, low, high, pay_up, pay_down, floor, nodes):
    """Net profit over maximum drawdown, less the complexity charge. BAD when it hardly bets."""
    got = pnl(f, low, high, pay_up, pay_down)
    if low >= high or len(got) < 0.01 * len(f):
        return BAD
    run = np.cumsum(got)
    drawdown = np.max(np.maximum.accumulate(np.maximum(run, 0)) - run)
    return run[-1] / max(drawdown, floor) - PER_NODE * nodes


def search(seed, train, population, generations):
    """All formulas tried with their training score. train = (x, pay_up, pay_down, floor)."""
    rng = random.Random(seed)
    x, pay_up, pay_down, floor = train
    seen = {}

    def fit(tree):
        if tree not in seen:
            f = factor(tree, x)
            seen[tree] = score(f, *cuts(f), pay_up, pay_down, floor, size(tree))
        return seen[tree]

    people = [grow(rng, 2 + i % 4) for i in range(population)]
    for _ in range(generations):
        ranked = sorted(set(people), key=fit, reverse=True)
        pick = lambda: max(rng.sample(people, TOURNAMENT), key=fit)  # noqa: E731
        people = ranked[:ELITES]
        while len(people) < population:
            parent = child = pick()
            if rng.random() < CROSS:
                child = cross(rng, child, pick())
            if rng.random() < MUTATE:
                child = mutate(rng, child)
            people.append(child if size(child) <= MAX_NODES else parent)
    for tree in people:
        fit(tree)
    return seen


def choose(seen, stretches):
    """The kept formula with the best BTC validation score among the 200 best in training, or None.

    stretches: per coin (train, validate, test), each (x, pay_up, pay_down, floor); BTC first."""
    best = None
    for tree in sorted(seen, key=seen.get, reverse=True)[:200]:
        if seen[tree] <= 0:
            break
        scores = []
        for train, validate, test in stretches:
            low, high = cuts(factor(tree, train[0]))
            scores.append([score(factor(tree, part[0]), low, high, *part[1:], size(tree)) for part in (validate, test)])
        passed = sum(s[0] > 0 for s in scores) >= min(3, len(scores)) and scores[0][0] > 0 and scores[0][1] > 0
        if passed and (best is None or scores[0][0] > best[1][0][0]):
            best = (tree, scores)
    return best


def split(x, pay_up, pay_down, floor, t, start, end):
    """The 70 / 15 / 15 stretches of the rows with start <= t < end."""
    a, b = start + 0.70 * (end - start), start + 0.85 * (end - start)
    return [(x[k], pay_up[k], pay_down[k], floor) for k in ((t >= start) & (t < a), (t >= a) & (t < b), (t >= b) & (t < end))]


# ---- the two variants ----------------------------------------------------------------------------------------------

def load(work):
    coins = {}
    for coin in COINS:
        t, x, up = features.build(np.load(work / f"bars_{coin}.npy"))
        coins[coin] = (t, x, np.where(up == 1, WIN, -LOSE), np.where(up == 1, -LOSE, WIN), up)
    markets = sorted(json.loads((work / "opens_all.json").read_text()), key=lambda m: m["start"])
    row = {int(v): i for i, v in enumerate(coins["BTCUSDT"][0])}
    markets = [m for m in markets if m["start"] in row]
    cost = np.full((len(markets), 2), np.nan)  # what one share of Up, of Down costs with the fee
    for i, m in enumerate(markets):
        for side in (True, False):
            price = entry(m, side)[0]
            if price is not None:
                cost[i, 0 if side else 1] = price + fee(m, price)
    DATA.update(coins=coins, markets=markets, rows=np.array([row[m["start"]] for m in markets]), cost=cost,
                start=np.array([m["start"] for m in markets]), won_up=np.array([m["up"] for m in markets], float))


def run_a(job):
    """One seed, one 50-day period: mine on Binance bars before the switch, return the formula and its live bets."""
    seed, period, population, generations = job
    switch = DATA["start"][0] + period * LIFE
    stretches = [split(x, pay_up, pay_down, LOSE, t, switch - WINDOW, switch) for t, x, pay_up, pay_down, up in DATA["coins"].values()]
    seen = search(seed * 100 + period, stretches[0][0], population, generations)
    best = choose(seen, stretches)
    out = {"variant": "A", "seed": seed, "period": period, "tried": len(seen), "formula": None, "bets": []}
    if best:
        tree, scores = best
        t, x = DATA["coins"]["BTCUSDT"][:2]
        low, high = cuts(factor(tree, x[(t >= switch - WINDOW) & (t < switch)]))
        out.update(formula=text(tree), nodes=size(tree), train=seen[tree], scores=scores, bets=live(tree, low, high, switch, switch + LIFE))
    return out


def run_b(job):
    """One seed: mine on the first 70 days of markets at real prices and outcomes, bet the rest."""
    seed, population, generations = job
    first = DATA["start"][0]
    switch = first + 70 * DAY
    x = DATA["coins"]["BTCUSDT"][1][DATA["rows"]]
    stretches = [split(x, DATA["won_up"] - DATA["cost"][:, 0], (1 - DATA["won_up"]) - DATA["cost"][:, 1], 0.5, DATA["start"], first, switch)]
    seen = search(9000 + seed, stretches[0][0], population, generations)
    best = choose(seen, stretches)
    out = {"variant": "B", "seed": seed, "period": 0, "tried": len(seen), "formula": None, "bets": []}
    if best:
        tree, scores = best
        low, high = cuts(factor(tree, x[DATA["start"] < switch]))
        out.update(formula=text(tree), nodes=size(tree), train=seen[tree], scores=scores, bets=live(tree, low, high, switch, switch + 1000 * DAY))
    return out


def live(tree, low, high, start, end):
    """Bets on the markets that start in [start, end): [day, real profit a share, won on Polymarket, won on the bar, price with fee]."""
    k = (DATA["start"] >= start) & (DATA["start"] < end)
    f = factor(tree, DATA["coins"]["BTCUSDT"][1][DATA["rows"][k]])
    bar_up = DATA["coins"]["BTCUSDT"][4][DATA["rows"][k]]
    bets = []
    for value, day, cost, won_up, bar in zip(f, DATA["start"][k] // DAY, DATA["cost"][k], DATA["won_up"][k], bar_up):
        side = 0 if value > high else 1 if value < low else None
        if side is not None and np.isfinite(cost[side]):
            won = won_up if side == 0 else 1 - won_up
            bets.append([int(day), float(won - cost[side]), float(won), float(bar == 1 - side), float(cost[side])])
    return bets


def summary(name, runs):
    bets = np.array([b for r in runs for b in r["bets"]], float)
    print(f"\n{name}: {len(runs)} runs, {sum(r['formula'] is not None for r in runs)} produced a formula, {len(bets)} bets")
    if len(bets) < 20:
        return None
    mean, t, first, second = clustered(bets[:, 1], bets[:, 0])
    video = np.where(bets[:, 3] == 1, WIN, -LOSE)
    print(f"  won {bets[:, 2].mean():.2%} on Polymarket's outcome, {bets[:, 3].mean():.2%} on the Binance bar; cost with fee {bets[:, 4].mean():.3f}")
    print(f"  the video's accounting for these bets: ${video.mean():+.3f} a $5 bet ({video.mean() / 5:+.1%})")
    print(f"  real profit a share {mean:+.4f} (t {t:+.1f} by day); first half {first:+.4f}, second half {second:+.4f}")
    seeds = sorted({r["seed"] for r in runs})
    totals = [sum(b[1] for r in runs if r["seed"] == s for b in r["bets"]) for s in seeds]
    print(f"  by seed, total real profit in shares: {' '.join(f'{v:+.1f}' for v in totals)} -> {sum(v > 0 for v in totals)} of {len(seeds)} above zero")
    return mean, t, first, second


def main():
    work = Path(sys.argv[1])
    seeds_a, seeds_b, population, generations = (int(v) for v in sys.argv[2:6]) if len(sys.argv) > 5 else (10, 5, 1000, 40)
    load(work)
    days = (DATA["start"][-1] - DATA["start"][0]) / DAY
    print(f"{len(DATA['markets'])} markets over {days:.0f} days; population {population}, {generations} generations")
    jobs_a = [(seed, period, population, generations) for seed in range(1, seeds_a + 1) for period in range(int(days // 50) + 1)]
    jobs_b = [(seed, population, generations) for seed in range(1, seeds_b + 1)]
    with Pool(4) as pool:
        runs_a = pool.map(run_a, jobs_a, chunksize=1)
        runs_b = pool.map(run_b, jobs_b, chunksize=1)
    for r in runs_a + runs_b:
        got = np.array(r["bets"], float).reshape(-1, 5)
        tail = "no formula passed validation" if r["formula"] is None else (
            f"train {r['train']:+.1f}, validation {' '.join(f'{s[0]:+.1f}' for s in r['scores'])}, test {r['scores'][0][1]:+.1f} | "
            f"{len(got)} bets, bar {got[:, 3].mean() if len(got) else float('nan'):.1%}, Polymarket {got[:, 2].mean() if len(got) else float('nan'):.1%}, "
            f"real {got[:, 1].sum():+.1f} shares | {r['formula']}")
        print(f"{r['variant']} seed {r['seed']} period {r['period']}: {r['tried']} formulas tried; {tail}")
    primary = summary("Variant A: the video's search, mined on Binance bars", runs_a)
    summary("Variant B: the search aimed at real prices and outcomes (first 70 days), bets in the last 50", runs_b)
    mean, t, first, second = primary or (0, 0, 0, 0)
    print(f"\nVerdict: {'PASS' if mean > 0 and t >= 3 and first > 0 and second > 0 else 'FAIL'} (variant A needs profit above zero, t of 3 or more, both halves above zero)")
    (work / "gp_runs.json").write_text(json.dumps(runs_a + runs_b))


if __name__ == "__main__":
    main()
