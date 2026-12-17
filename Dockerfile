# The simulated machine's Linux system, and QEMU to run it.
FROM alpine:3.22 AS guest
RUN apk add --no-cache python3 python3-pyc iproute2 iproute2-tc nftables linux-virt

FROM debian:trixie-slim
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends qemu-system-x86 python3 cpio zstd \
    && rm -rf /var/lib/apt/lists/*
COPY --from=guest / /guest
RUN mkdir /machine && mv /guest/boot/vmlinuz-virt /machine/vmlinuz && rm -rf /guest/boot
COPY guest/init guest/agent.py /guest/
RUN chmod +x /guest/init && cd /guest && find . | LC_ALL=C sort \
    | cpio --reproducible -o -H newc 2>/dev/null | zstd -q -6 > /machine/base.img && rm -rf /guest
COPY explore.py /
ENTRYPOINT ["python3", "-u", "/explore.py"]
