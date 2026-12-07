# PROTOTYPE (throwaway): Linux test bed for the lysis Linux spike.
# CPython 3.14 from the official image (built against Debian trixie's glibc 2.41, like distro Pythons, so
# subprocess can take the posix_spawn path) plus uv-managed CPython 3.10-3.13 and 3.15 (python-build-standalone,
# built against an old glibc) for the INS-6 matrix and as "another interpreter" without the lysis bootstrap.
FROM python:3.14-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
        git procps psmisc util-linux gcc libc6-dev ca-certificates curl sudo \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/
ENV UV_PYTHON_INSTALL_DIR=/opt/uvpy UV_LINK_MODE=copy
RUN uv python install 3.10 3.11 3.12 3.13 3.15 && chmod -R a+rX /opt/uvpy
RUN pip install --no-cache-dir psutil==7.* && useradd -m -u 1000 runner \
    && echo 'runner ALL=(root) NOPASSWD: /usr/local/bin/lysis-cg-delegate' > /etc/sudoers.d/runner
# cgroup v1 delegation for the EXE-7 'cgroup' mechanism (what systemd's Delegate=yes gives a user on cgroup v2)
RUN printf '#!/bin/sh\nset -e\nfor c in memory freezer pids; do d=/sys/fs/cgroup/$c/lysis; mkdir -p $d; chown -R runner $d; done\n' \
        > /usr/local/bin/lysis-cg-delegate && chmod 755 /usr/local/bin/lysis-cg-delegate
USER runner
WORKDIR /work
