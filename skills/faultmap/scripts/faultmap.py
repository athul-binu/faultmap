"""Build an offline FaultMap report from a reviewed dependency model."""

import argparse
from collections import deque
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit


ASSETS = Path(__file__).resolve().parent.parent / "assets"
KINDS = ("feature", "service", "store", "queue", "external")
SEVERITY = ("Healthy", "Possible impact", "Degraded", "Unavailable")
LIMIT = {"unknown": 1, "optional": 2, "required": 3}


def environment_hosts(environment):
    if isinstance(environment, list):
        values = [entry.partition("=")[2] for entry in environment if isinstance(entry, str)]
    elif isinstance(environment, dict):
        values = environment.values()
    else:
        return
    for value in values:
        if not isinstance(value, str) or "$" in value:
            continue
        try:
            yield urlsplit(value if "://" in value else "//" + value).hostname
        except ValueError:
            continue


def scan(path):
    try:
        import yaml
    except ImportError:
        raise ValueError("Compose scanning requires PyYAML. You can also supply model JSON directly.") from None

    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        raise ValueError(f"Cannot parse Compose YAML{where}. Review tags and syntax.") from None
    services = config.get("services") if isinstance(config, dict) else None
    if not isinstance(services, dict) or not services:
        raise ValueError("Expected a nonempty Compose services mapping.")
    if any(not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", key) for key in services):
        raise ValueError("Expected string service names in Compose.")
    nodes = []
    edges = []
    for name, service in services.items():
        if not isinstance(service, dict):
            raise ValueError(f"Check the service definition for {name}.")
        image = str(service.get("image", "")).split("/")[-1].split(":")[0]
        kind = "service"
        if image in {"postgres", "redis", "mysql", "mariadb", "mongo", "valkey"}:
            kind = "store"
        elif image in {"rabbitmq", "kafka", "nats"}:
            kind = "queue"
        nodes.append({"id": name, "label": name, "kind": kind})
        references = {}
        dependencies = service.get("depends_on") or []
        if not isinstance(dependencies, (list, dict)):
            raise ValueError(f"Invalid depends_on for {name}.")
        for target in dependencies:
            if not isinstance(target, str) or target not in services:
                raise ValueError(f"An unresolved depends_on in {name} needs a merged model.")
            references[target] = "depends_on"
        for entry in service.get("links") or []:
            if isinstance(entry, str):
                references[entry.split(":")[0]] = "links"
        for host in environment_hosts(service.get("environment")):
            if host in services:
                references[host] = "environment host"
        for target, source in references.items():
            if target in services and target != name:
                edges.append({"from": name, "to": target, "mode": "unknown",
                              "reason": f"{path.name} · {source} reference. Verify runtime behavior."})
    return {"title": path.parent.resolve().name or "Compose project", "nodes": nodes, "edges": edges,
            "notes": "Draft from one Compose file. Service references need runtime review. Profiles, external files and variable substitutions are unresolved."}


def validate(model):
    if not isinstance(model, dict) or not isinstance(model.get("nodes"), list) or not model["nodes"]:
        raise ValueError("Supply a nonempty nodes array.")
    if not isinstance(model.get("edges"), list):
        raise ValueError("Supply an edges array.")
    for field in ("title", "notes"):
        if not isinstance(model.get(field, ""), str):
            raise ValueError(f"Expected text for {field}.")
    ids = set()
    for node in model["nodes"]:
        if not isinstance(node, dict) or node.get("kind") not in KINDS:
            raise ValueError(f"Choose a node kind from {KINDS}.")
        for field in ("id", "label"):
            if not isinstance(node.get(field), str) or not node[field].strip():
                raise ValueError(f"Each node needs a nonempty {field}.")
        if node["id"] in ids:
            raise ValueError(f"Duplicate node ID {node['id']}.")
        ids.add(node["id"])
    pairs = set()
    for index, edge in enumerate(model["edges"]):
        if not isinstance(edge, dict) or edge.get("mode") not in tuple(LIMIT):
            raise ValueError(f"Invalid mode on edge {index}.")
        pair = edge.get("from"), edge.get("to")
        if any(not isinstance(key, str) or key not in ids for key in pair):
            raise ValueError(f"Unresolved node on edge {index}.")
        if pair in pairs or pair[0] == pair[1]:
            raise ValueError(f"Duplicate or self-referencing edge {index}.")
        pairs.add(pair)
        if not isinstance(edge.get("reason"), str) or not edge["reason"].strip():
            raise ValueError(f"Missing reason on edge {index}.")


def simulate(incoming, failed):
    # The witness edge points from each affected consumer back toward the outage.
    impacts = {failed: (3, None)}
    pending = deque([failed])
    while pending:
        dependency = pending.popleft()
        severity = impacts[dependency][0]
        for consumer, cap, edge_index in incoming[dependency]:
            effect = min(severity, cap)
            if effect > impacts.get(consumer, (0, None))[0]:
                impacts[consumer] = effect, edge_index
                pending.append(consumer)
    return impacts


def layout(count, edges):
    if not shutil.which("dot"):
        return None
    # Only numeric indices enter DOT. Labels and notes remain plain browser text.
    lines = ["digraph {", "graph [nodesep=0.8, ranksep=0.95];",
             'node [shape=box, width=2.6, height=1.05, fixedsize=true, label=""];']
    lines.extend(f"n{i};" for i in range(count))
    lines.extend(f"n{edge['from']} -> n{edge['to']};" for edge in edges)
    result = subprocess.run(["dot", "-Tplain"], input="\n".join(lines + ["}"]),
                            capture_output=True, text=True, timeout=25, check=True)
    boxes = [None] * count
    curves = {}
    for line in result.stdout.splitlines():
        fields = line.split()
        if fields[0] == "graph":
            width, height = map(float, fields[2:4])
        elif fields[0] == "node":
            x, y, w, h = map(float, fields[2:6])
            boxes[int(fields[1][1:])] = [x - w / 2, height - y - h / 2, w, h]
        elif fields[0] == "edge":
            pair = int(fields[1][1:]), int(fields[2][1:])
            coords = list(map(float, fields[4:4 + 2 * int(fields[3])]))
            curves[pair] = [[x, height - y] for x, y in zip(coords[::2], coords[1::2])]
    return {"width": width, "height": height, "boxes": boxes,
            "curves": [curves[e["from"], e["to"]] for e in edges]}


def render(model, failed):
    nodes = model["nodes"]
    ids = {node["id"]: i for i, node in enumerate(nodes)}
    if failed is not None and failed not in ids:
        raise ValueError("Unknown outage ID. Choose from " + ", ".join(ids))
    incoming = [[] for node in nodes]
    edges = []
    for edge in model["edges"]:
        source, target = ids[edge["from"]], ids[edge["to"]]
        incoming[target].append((source, LIMIT[edge["mode"]], len(edges)))
        edges.append({"from": source, "to": target, "mode": edge["mode"], "reason": edge["reason"]})
    outcomes = [simulate(incoming, i) for i in range(len(nodes))]
    data = {"title": model.get("title") or "Dependency map", "notes": model.get("notes", ""),
            "nodes": [{"label": n["label"], "kind": n["kind"]} for n in nodes],
            "edges": edges, "initial": ids.get(failed, -1), "states": SEVERITY,
            "outcomes": outcomes, "layout": layout(len(nodes), edges)}
    if not data["layout"]:
        print("Graphviz dot unavailable. Using the dependency list.")
    if failed is not None:
        for index, (severity, _) in outcomes[ids[failed]].items():
            print(f"{SEVERITY[severity]:16} {nodes[index]['label']}")
    template = (ASSETS / "report.html").read_text(encoding="utf-8")
    payload = json.dumps(data, separators=(",", ":")).replace("<", "\\u003c")
    return template.replace("<!--MODEL-->", payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("scan", "render"):
        action = actions.add_parser(name)
        action.add_argument("input", type=Path)
        action.add_argument("-o", "--output", required=True, type=Path)
        if name == "render":
            action.add_argument("--fail", help="Initial failed node ID")
    args = parser.parse_args()
    try:
        if args.input.resolve() == args.output.resolve():
            raise ValueError("Use different input and output paths.")
        if args.action == "scan":
            model = scan(args.input)
            validate(model)
            content = json.dumps(model, indent=2) + "\n"
        else:
            model = json.loads(args.input.read_text(encoding="utf-8"))
            validate(model)
            content = render(model, args.fail)
        with tempfile.NamedTemporaryFile("w", dir=args.output.parent, encoding="utf-8", delete=False) as file:
            try:
                file.write(content)
                file.close()
                os.replace(file.name, args.output)
            finally:
                Path(file.name).unlink(missing_ok=True)
        print(args.output.resolve())
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
