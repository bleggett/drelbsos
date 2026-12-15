#!/bin/bash

set -ouex pipefail

echo "::group::Executing server preinstall"
trap 'echo "::endgroup::"' EXIT

dnf5 -y config-manager addrepo --from-repofile=https://download.docker.com/linux/fedora/docker-ce.repo

cat > /etc/yum.repos.d/plex.repo <<'REPO'
[plex]
name=Plex Media Server
baseurl=https://repo.plex.tv/rpm/
enabled=1
gpgcheck=1
gpgkey=https://downloads.plex.tv/plex-keys/PlexSign.v2.key
REPO
