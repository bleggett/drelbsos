#!/usr/bin/bash

set -eoux pipefail

echo "::group::Executing server postinstall"
trap 'echo "::endgroup::"' EXIT

SCRIPT_DIR="$(dirname "$(readlink -f "$0")")"

cp -r "${SCRIPT_DIR}/files/." /

# Plex's %pre exits 1 unless PID 1 is systemd, which it never is in a build, so
# install without scriptlets and do their work here (user, groups, SELinux
# module, unit enable).
dnf5 -y install --setopt=tsflags=noscripts plexmediaserver
systemd-sysusers /usr/lib/sysusers.d/plexmediaserver.conf
semodule -i /usr/lib/plexmediaserver/plexrsync.pp

# docker-ce's %post only loads these when selinuxenabled, which is false in a build.
semodule -i /usr/share/docker-ce/selinux/docker-af-alg-deny.cil \
    /usr/share/docker-ce/selinux/docker-af-vsock-deny.cil

# setsebool refuses to run with SELinux disabled, as it is in a build, so this
# needs semanage, which is only a build tool here.
dnf5 -y install policycoreutils-python-utils
# nginx reverse-proxies to the docker-published ports on localhost.
semanage boolean -N -m --on httpd_can_network_connect
# sshd moves to 2222 (sshd_config.d/10-port.conf), which policy only knows as unreserved_port_t.
semanage port -N -a -t ssh_port_t -p tcp 2222
dnf5 -y remove policycoreutils-python-utils

systemctl enable \
    docker.service \
    nginx.service \
    certbot-renew.timer \
    plexmediaserver.service \
    roonserver.service \
    cockpit.socket \
    avahi-daemon.service \
    thermald.service

# Don't ship the third-party repos preinstall added enabled.
dnf5 -y config-manager setopt docker-ce-stable.enabled=0 plex.enabled=0
