#!/bin/bash
# Installs the pinned gitleaks on a GitHub runner.
set -euo pipefail
sha256=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb # changes with the version
version=$(cat .githooks/gitleaks-version)
curl -fsSL -o /tmp/gitleaks.tar.gz \
    "https://github.com/gitleaks/gitleaks/releases/download/v${version}/gitleaks_${version}_linux_x64.tar.gz"
echo "$sha256  /tmp/gitleaks.tar.gz" | sha256sum --check
sudo tar -xzf /tmp/gitleaks.tar.gz -C /usr/local/bin gitleaks
