"""Stop the whole compose project, every profile included, and fail loudly if anything is left behind.

    python docker/stack_down.py        docker compose --profile "*" down
    python docker/stack_down.py -v     the same, and remove the project's volumes (make reset, make demo step 1)

A plain `docker compose down` ignores services in an inactive profile. With the opt-in pgAdmin running it removes the
other containers, cannot remove the network ("still in use") and still exits 0, so a caller carries on over a
half-stopped stack. This helper names every profile, then checks the result and exits 1 when a container, the project's
network or (with -v) a project volume is still there.
"""

import json
import subprocess
import sys


def run(*args):
    return subprocess.run(args, capture_output=True, text=True, check=False)


def main(argv: list[str]) -> int:
    volumes = "-v" in argv
    compose = ["docker", "compose", "--profile", "*"]
    config = run(*compose, "config", "--format", "json")
    if config.returncode:
        print(config.stderr, file=sys.stderr)
        return 1
    project = json.loads(config.stdout)["name"]

    down = run(*compose, "down", *(["-v"] if volumes else []))
    print(down.stdout + down.stderr, end="")
    if down.returncode:
        print(f"docker compose down failed (exit {down.returncode})", file=sys.stderr)
        return 1

    left = []
    containers = run(*compose, "ps", "-aq").stdout.split()
    if containers:
        left.append(f"{len(containers)} container(s)")
    label = f"label=com.docker.compose.project={project}"
    networks = run("docker", "network", "ls", "-q", "--filter", label).stdout.split()
    if networks:
        left.append(f"{len(networks)} network(s) (still in use by a container outside this compose file?)")
    if volumes:
        kept = run("docker", "volume", "ls", "-q", "--filter", label).stdout.split()
        if kept:
            left.append(f"{len(kept)} volume(s)")
    if left:
        print(f"the stack is not fully stopped: {', '.join(left)} of project {project} remain", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
