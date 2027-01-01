#!/bin/bash
# First start of the server: Docker with its compose and buildx plugins, and swap for builds.
set -euo pipefail

dnf install -y docker
systemctl enable --now docker

plugins=/usr/local/lib/docker/cli-plugins
mkdir -p "$plugins"
cd /tmp

fetch() { # release URL, file name, checksum list, installed name
  curl -fsSLO "$1/$2"
  curl -fsSL "$1/$3" | awk -v f="*$2" '$2 == f' | sha256sum -c -
  install -m 0755 "$2" "$plugins/$4"
}

fetch https://github.com/docker/compose/releases/download/v2.39.4 \
  docker-compose-linux-aarch64 docker-compose-linux-aarch64.sha256 docker-compose
fetch https://github.com/docker/buildx/releases/download/v0.27.0 \
  buildx-v0.27.0.linux-arm64 checksums.txt docker-buildx

fallocate -l 2G /swapfile
chmod 600 /swapfile
mkswap /swapfile
swapon /swapfile
echo "/swapfile none swap sw 0 0" >> /etc/fstab
