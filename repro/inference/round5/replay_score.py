import json
import sys
from collections import Counter
from statistics import median

from score import MODELS, percentile

cases = {}
errors = Counter()
for line in open(sys.argv[1]):
    r = json.loads(line)
    group = cases.setdefault(r["case"], {})
    arm = r["arm"]
    observed = [tuple(e[k] for k in ("route", "requested", "served")) for e in r["responses"]]
    valid = observed == [MODELS[arm]]
    if arm == "C" and "--hosted" in sys.argv:
        valid = (valid or observed == [(*MODELS["C"][:2], "google/gemma-4-31B-it")]) and (
            r["responses"][0].get("deployment") or "").startswith("livekit/livekit_gemma_")
    if r.get("error") or not valid:
        errors[arm, r.get("error", "model")] += 1
        continue
    assert arm not in group
    group[arm] = r

matched = [g for g in cases.values() if len(g) == 3]
print(len(cases), "inputs", len(matched), "complete triples", errors)
for image in (None, False, True):
    sample = [g for g in matched if image is None or g["A"]["image"] == image]
    print("image", image, "n", len(sample))
    for arm in "ABC":
        rows = [g[arm] for g in sample]
        times = [r["ms"] for r in rows]
        print(arm, "p50", median(times), "p90", percentile(times, .9),
              "kind matches", sum(r["kind"] == r["logged"] for r in rows),
              "prompt median", median(r["usage"][0] for r in rows if r.get("usage")))
    diffs = [g["B"]["usage"][0] - g["A"]["usage"][0] for g in sample
             if g["B"].get("usage") and g["A"].get("usage")]
    print("B-A tokens", len(diffs), median(diffs), Counter(diffs).most_common(5))
    if "--hosted" in sys.argv:
        print(Counter((g["B"]["responses"][0]["deployment"], g["B"]["usage"][0] - g["A"]["usage"][0])
                      for g in sample if g["A"].get("usage") and g["B"].get("usage")).most_common(10))
