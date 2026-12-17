FROM python:3.12-alpine
# The image has no compiled files, and compiling them in the simulated machine is slow.
RUN python -m compileall -q /usr/local/lib/python3.12 || true
COPY server.py /
CMD ["python", "-u", "/server.py"]
