FROM docker.io/library/node:26-bookworm@sha256:7c3962174e5880a36b74e44dccae51732f84818f4223577994084ffbcb2dc9da
LABEL org.opencontainers.image.source="https://github.com/SpyrosPsarras/epaflix"

# Build from 2-k3s/13.t3code. Same base and Debian packages as the T3 image, so commands behave the same.
COPY env/tools/os-packages.txt /tmp/os-packages.txt
RUN apt-get update && xargs -a /tmp/os-packages.txt apt-get install -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_* /tmp/os-packages.txt
COPY runner/entrypoint.sh /usr/local/bin/t3-runner
ENV HOME=/home/t3
RUN mkdir -p /home/t3 && chown 1000:1000 /home/t3
USER 1000:1000
WORKDIR /home/t3
CMD ["bash", "/usr/local/bin/t3-runner"]
