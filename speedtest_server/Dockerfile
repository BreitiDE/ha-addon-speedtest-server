ARG BUILD_FROM
FROM ${BUILD_FROM}

# The base images ship with bashio. We add python3 (no extra Python
# dependencies are needed - speedtest_server uses only the stdlib).
RUN apk add --no-cache python3

WORKDIR /app

# Application code (Python package + the addon entrypoint wrapper).
COPY app/ /app/

# Default run-script. The supervisor will invoke this as PID 1.
COPY run.sh /run.sh
RUN chmod a+x /run.sh

# Document the ports - actual publishing is controlled by config.yaml.
EXPOSE 8080
EXPOSE 8099

CMD ["/run.sh"]
