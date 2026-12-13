#!/usr/bin/env python3
"""Interactive terminal client that mimics the HttpClient watch app.

Fetches the /endpoints definition from a running bridge instance, lets
you navigate the group/route hierarchy like on the watch, and calls the
selected route.

Usage:
    uv run python test_client.py --base-url http://localhost:8100 --api-key <API_KEY>
"""

import argparse
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass


@dataclass
class Node:
    node_id: str
    name: str
    path: str | None = None
    children: list["Node"] | None = None


def fetch(url: str, api_key: str) -> str:
    request = urllib.request.Request(url, headers={"Authorization": api_key})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"HTTP {exc.code} calling {url}: {body}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"Could not reach {url}: {exc.reason}") from exc


def parse_endpoints(definition: str) -> Node:
    root: Node | None = None
    stack: list[tuple[int, Node]] = []

    for line in definition.splitlines():
        line = line.strip()
        if not line:
            continue

        level = len(line) - len(line.lstrip("-"))
        rest = line[level:].strip()
        parts = [p.strip() for p in rest.split(",")]

        if len(parts) == 2:
            node = Node(node_id=parts[0], name=parts[1], children=[])
        elif len(parts) >= 3:
            node = Node(node_id=parts[0], name=parts[1], path=",".join(parts[2:]))
        else:
            continue

        if root is None:
            root = node
            stack = [(level, node)]
            continue

        while stack and stack[-1][0] >= level:
            stack.pop()
        if not stack:
            stack = [(level, root)]

        stack[-1][1].children.append(node)
        if node.children is not None:
            stack.append((level, node))

    if root is None:
        root = Node(node_id="root", name="All", children=[])
    return root


def print_menu(node: Node) -> None:
    print(f"\n== {node.name} ==")
    for i, child in enumerate(node.children, start=1):
        marker = "  " if child.path else "> "
        print(f"{marker}{i}. {child.name}")
    print("  0. Back" if node.name != "All" else "  0. Quit")


def call_route(url: str, api_key: str) -> None:
    print(f"\nGET {url}")
    request = urllib.request.Request(url, headers={"Authorization": api_key})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            body = response.read().decode("utf-8", errors="replace")
            print(f"-> {response.status} {body}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"-> {exc.code} {body}")
    except urllib.error.URLError as exc:
        print(f"-> could not reach server: {exc.reason}")


def navigate(root: Node, base_url: str, api_key: str) -> None:
    path = [root]
    while True:
        current = path[-1]
        print_menu(current)
        choice = input("> ").strip()

        if choice == "0":
            if len(path) == 1:
                return
            path.pop()
            continue

        if not choice.isdigit() or not (1 <= int(choice) <= len(current.children)):
            print("Invalid choice.")
            continue

        selected = current.children[int(choice) - 1]
        if selected.path:
            call_route(f"{base_url}{selected.path}", api_key)
        else:
            path.append(selected)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url", default="http://localhost:8100", help="Bridge base URL"
    )
    parser.add_argument(
        "--api-key", required=True, help="API key for the Authorization header"
    )
    args = parser.parse_args()

    base_url = args.base_url.rstrip("/")
    definition = fetch(f"{base_url}/endpoints", args.api_key)
    root = parse_endpoints(definition)

    if not root.children:
        print("No routes found in the endpoint definition.")
        sys.exit(1)

    navigate(root, base_url, args.api_key)


if __name__ == "__main__":
    main()
