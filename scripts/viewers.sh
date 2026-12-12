set -e

if [ "$PYPDFFORM_ENV" != "container" ]; then
  source "./venv/bin/activate"
fi

python -m scripts.viewers
