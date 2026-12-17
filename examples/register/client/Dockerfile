FROM python:3.12-alpine
# The image has no compiled files, and compiling them in the simulated machine is slow.
RUN python -m compileall -q /usr/local/lib/python3.12 || true
ENV PYTHONPATH=/app
COPY register.py checks.py ready.py /app/
COPY test/ /opt/antithesis/test/v1/
RUN chmod -R +x /opt/antithesis
CMD ["python", "-u", "/app/ready.py"]
