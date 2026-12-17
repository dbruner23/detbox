FROM busybox:1.37
COPY ready.sh /
COPY test/ /opt/antithesis/test/v1/
RUN chmod -R +x /ready.sh /opt/antithesis && mkdir /state && chmod 777 /state
WORKDIR /state
CMD ["/ready.sh"]
