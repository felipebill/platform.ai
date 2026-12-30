#!/usr/bin/env bash
# Builds the image of the agents with the commit of the code, and starts the containers.
# The image has no git, so this is how each attempt of a run can say which code it used.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

# Without git the records say "unknown", which is better than a guess.
if commit="$(git rev-parse HEAD)" && changes="$(git status --porcelain -- .)"; then
  export PLATFORM_COMMIT="${commit}${changes:+-dirty}"
else
  export PLATFORM_COMMIT=""
fi
docker compose up --detach --build "$@"
