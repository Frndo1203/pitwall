"""The `docker` command, for the code that runs on the Mac. No agent and no patched code ever gets it."""

import subprocess

# A network that leads nowhere. Without `isolated`, a container still reaches this computer through the gateway address.
CLOSED = ["--internal", "--ipv6=false", "-o", "com.docker.network.bridge.gateway_mode_ipv4=isolated"]
# For every container: nothing can be written outside its folders, and no right of the system is left.
LOCKED = ["--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--ulimit=core=0"]


class DockerError(RuntimeError):
    pass


def docker(*args: str, stdin: str | None = None) -> str:
    """Returns what the command printed. An error never quotes `stdin`."""
    done = subprocess.run(["docker", *args], input=stdin, capture_output=True, text=True)
    if done.returncode:
        raise DockerError(f"docker {args[0]}: {done.stderr.strip()[-500:]}")
    return done.stdout + done.stderr


def remove(*containers: str, networks: tuple[str, ...] = (), volumes: tuple[str, ...] = ()) -> None:
    """Removes what exists, and ignores what does not."""
    for command in (["rm", "--force"], ["network", "rm"], ["volume", "rm"]):
        names = {"rm": containers, "network": networks, "volume": volumes}[command[0]]
        if names:
            subprocess.run(["docker", *command, *names], capture_output=True)
