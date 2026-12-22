#!/usr/bin/env bash
# Run indexers for Qdrant
# Usage: ./run.sh obsidian [args...]
#        ./run.sh repos [args...]

set -e

INDEXER="${1:?Usage: $0 <obsidian|repos> [args...]}"
shift

# Read paths from local config (yq needs Windows path conversion, before MSYS_NO_PATHCONV)
case "$INDEXER" in
    obsidian)
        # vault_path is the root of every vault; index the default vault
        # (vault_path/default_vault). Legacy configs without default_vault
        # use vault_path as the vault. Same rule as obsidian-notes/vault.sh.
        _root=$(yq '.obsidian.vault_path // ""' ~/ai/local.yaml)
        _vault=$(yq '.obsidian.default_vault // ""' ~/ai/local.yaml)
        export VAULT_PATH="${_root}${_vault:+/$_vault}"
        ;;
    repos)    export REPOS_BASE=$(yq '.repos.base_path' ~/ai/local.yaml) ;;
    *)        echo "Unknown indexer: $INDEXER (use 'obsidian' or 'repos')"; exit 1 ;;
esac

# Disable MSYS path mangling for docker (must be AFTER yq calls)
export MSYS_NO_PATHCONV=1

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# Prints which embedding hardware to use: nvidia, intel or cpu.
# Set INDEXER_ACCEL where detection can't see the device, e.g. an Intel iGPU
# from Git Bash: /dev/dxg only exists inside WSL2.
detect_accel() {
    if nvidia-smi -L >/dev/null 2>&1; then
        echo nvidia
    elif [[ -e /dev/dxg ]]; then
        echo intel
    else
        echo cpu
    fi
}

COMPOSE=(docker compose -f docker-compose.yml)
case "$INDEXER" in
    obsidian)
        SERVICE=obsidian-indexer
        CMD=(python index_obsidian.py --config /app/indexer.yaml)
        ;;
    repos)
        SERVICE=repo-indexer
        export REPOS_CONFIG="${REPOS_CONFIG:-repos-work.yaml}"
        CMD=(python3 index_repos.py --config "/app/$REPOS_CONFIG")
        ACCEL="${INDEXER_ACCEL:-$(detect_accel)}"
        case "$ACCEL" in
            nvidia|intel) COMPOSE+=(-f "docker-compose.$ACCEL-gpu.yml") ;;
            cpu) ;;
            *) echo "Unknown INDEXER_ACCEL: $ACCEL (use cpu, nvidia or intel)"; exit 1 ;;
        esac
        echo "Embedding on: $ACCEL"
        ;;
esac

# docker compose run replaces the default command when args are given, so
# always pass the full command.
"${COMPOSE[@]}" --profile "$INDEXER" run --rm "$SERVICE" "${CMD[@]}" "$@"
