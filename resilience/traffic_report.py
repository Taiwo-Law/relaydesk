"""Verify a single isolated traffic drill and write its GitHub job summary."""
import argparse
import json
import math
import os
from pathlib import Path


def require(condition, message):
    if not condition:
        raise ValueError(message)


def duration(event):
    seconds = event["seconds"]
    require(type(seconds) in (int, float) and math.isfinite(seconds) and seconds > 0,
            "Invalid rollback duration")
    return seconds


def count(row, key):
    n = row[key]
    require(type(n) is int and n >= 0, f"Invalid {key} sample count")
    return n


def summarize(drill, events):
    rows = iter(events)

    def take(name, **expected):
        row = next(rows, {})
        require(row.get("event") == name, f"Missing or out-of-order event {name}")
        for key, value in expected.items():
            require(type(row.get(key)) is type(value) and row[key] == value,
                    f"Unexpected {key} in {name}")
        return row

    require(drill in ("bluegreen", "canary"), "Unknown drill")
    bluegreen = drill == "bluegreen"
    label = "blue-green" if bluegreen else "canary"
    take("starting", cases=[label])
    take("lab schema initialized")
    take("app database check passed")
    lines = [f"## {label.capitalize()} deployment verified", ""]
    if bluegreen:
        take("route verified", backend="blue")
        take("route verified", backend="green")
        take("three consecutive readiness failures", injected=True)
        take("route verified", backend="blue")
        elapsed = duration(take("traffic restored"))
        samples = take("proxy health samples", errors=0)
        blue, green = count(samples, "blue"), count(samples, "green")
        require(blue >= 6 and green >= 3, "Insufficient samples across both routes")
        lines.append(f"Blue → green → blue. Health samples included {blue} blue, "
                     f"{green} green and zero errors.")
    else:
        lines.extend(["| Phase | Target green | Blue | Green |", "|---|---:|---:|---:|"])

        def measure(phase, target):
            row = take("traffic measured", phase=phase, target=target)
            blue, green = count(row, "blue"), count(row, "green")
            tolerance = 0 if target in (0, 100) else 2
            require(blue + green == 100 and abs(green - target) <= tolerance,
                    f"Invalid traffic distribution at {phase} {target}%")
            lines.append(f"| {phase} | {target}% | {blue} | {green} |")

        def restore(reason):
            measure(reason, 0)
            return duration(take("blue restored", reason=reason))

        restore("initial baseline")
        for target in (10, 25, 50, 100):
            measure("healthy", target)
            take("stage accepted", phase="healthy", target=target)
        restore("reset after healthy rollout")
        measure("failure", 10)
        take("stage accepted", phase="failure", target=10)
        measure("failure", 25)
        take("green fault injected", target=25)
        take("canary rejected", target=25)
        elapsed = restore("rollback")
    take("disposable stack removed")
    take("all requested checks passed")
    require(next(rows, None) is None, "Unexpected trailing event")
    lines.extend(["", f"Rollback decision to verified blue routing took **{elapsed:.3f} s**.",
                  "", "Disposable stack cleanup confirmed."])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("drill", choices=("bluegreen", "canary"))
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    paths = ([args.report] if args.report else
             list((Path.home() / "RelayDesk-reports").glob("rdlab*.json")))
    require(len(paths) == 1, "Expected one JSON report. Use --report PATH locally.")
    report = json.loads(paths[0].read_text(encoding="utf-8"))
    output = summarize(args.drill, report["events"])
    print(output)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
            print(output, file=stream)


if __name__ == "__main__":
    main()
