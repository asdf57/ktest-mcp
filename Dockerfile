# ktest-mcp over HTTP in a container. One container serves one profile.
#
#   docker build --build-arg UID="$(id -u)" -t ktest-mcp .
#
# The container runs as a user that is not root (UID, default 10001).
#
# Mount these files read-only:
#   the inventory, the SSH key, the known_hosts file, the kubeconfig and the token file.
# The container user must be able to read them.
#
# SSH refuses a node that is not in the known_hosts file.
# The agent must have no access to the container, to its files, or to Docker.
# See docs/running.md.
FROM python:3.12-slim

ARG UID=10001
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-client git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
# The lock gets ktest-api from GitHub over ssh. The repository is public: the build gets it over https.
RUN git config --global url."https://github.com/".insteadOf "ssh://git@github.com/" \
    && UV_NO_GITHUB_FAST_PATH=1 uv sync --frozen --no-dev --no-editable \
    && rm -rf /root/.cache

RUN useradd --uid "$UID" --create-home ktest
USER ktest
ENV PATH=/app/.venv/bin:$PATH PROFILE=read
EXPOSE 8080
CMD ["sh", "-c", "exec ktest-mcp --inventory /etc/ktest-mcp/inventory.yaml --ssh-key /etc/ktest-mcp/ssh_key --known-hosts /etc/ktest-mcp/known_hosts --kubeconfig /etc/ktest-mcp/kubeconfig --http 0.0.0.0:8080 --token-file /run/secrets/ktest-mcp-token --profile \"${PROFILE:-read}\""]
