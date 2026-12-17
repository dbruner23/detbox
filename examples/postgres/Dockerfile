FROM postgres:16-alpine
COPY report.sh ready.sh /app/
COPY test/ /opt/antithesis/test/v1/
RUN chmod -R +x /opt/antithesis /app
ENTRYPOINT ["/app/ready.sh"]
