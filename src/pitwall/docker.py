"""The `docker` command, for the code that runs on the Mac. No agent and no patched code ever gets it."""

import re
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
    """Removes what exists. Containers go first. Raises if something is still there, or if Docker does not answer."""
    commands = [["rm", "--force", "--volumes", name] for name in containers]
    commands += [["network", "rm", name] for name in networks] + [["volume", "rm", name] for name in volumes]
    for command in commands:
        try:
            docker(*command)
        except DockerError as error:
            if not re.search("no such (container|volume)|network .* not found", str(error), re.IGNORECASE):
                raise
