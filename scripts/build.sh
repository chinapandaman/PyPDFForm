# Stop at the first failure, so the optional-tool check at the end can't hide
# it. pipefail also catches a failed uv download, which would otherwise pipe an
# empty script to sh.
set -eo pipefail

if ! command -v uv &> /dev/null
then
  echo "uv not found, installing..."
  wget -qO- https://astral.sh/uv/install.sh | sh
  source $HOME/.local/bin/env
else
  echo "uv is already installed."
fi

if [ ! -d "./venv" ]; then
  uv venv venv
fi

if [ "$PYPDFFORM_ENV" != "container" ]; then
  source "./venv/bin/activate"
fi

uv pip install -U -r pyproject.toml --all-extras
uv pip install -e .

mkdir -p temp

bash ./scripts/check_tools.sh
