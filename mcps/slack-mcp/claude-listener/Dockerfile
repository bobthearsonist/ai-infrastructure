# syntax=docker/dockerfile:1
# Python for the listener, and the `claude` command it runs.

FROM node:22-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS claude
WORKDIR /claude
COPY package.json package-lock.json ./
# npm checks each package against the lockfile. The package for this platform is one native
# program, so its install script and Node itself aren't needed after this stage.
RUN npm ci --ignore-scripts --no-audit --no-fund \
 && install -m 0755 node_modules/@anthropic-ai/claude-code-linux-*/claude /usr/local/bin/claude

FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7
COPY --from=claude /usr/local/bin/claude /usr/local/bin/claude
WORKDIR /opt/claude-listener
COPY requirements.txt ./
RUN pip install --no-cache-dir --disable-pip-version-check \
      --require-hashes --only-binary :all: -r requirements.txt

# New named volumes take their owner from these folders, so the user has to be known at build
# time. It must also be able to read the two token files on the host.
ARG UID=1000
ARG GID=1000
RUN groupadd --non-unique --gid "$GID" listener \
 && useradd --uid "$UID" --gid listener --no-create-home --home-dir /home/listener \
      --shell /usr/sbin/nologin listener \
 && install -d -m 0700 -o listener -g listener /home/listener /state

COPY routing.py state.py delivery.py listener.py ./

# Updates come from the lockfile, never from claude itself.
ENV HOME=/home/listener DISABLE_AUTOUPDATER=1 PYTHONDONTWRITEBYTECODE=1
USER listener
ENTRYPOINT ["python3", "/opt/claude-listener/listener.py"]
