set -e

if [ "$PYPDFFORM_ENV" != "container" ]; then
  source "./venv/bin/activate"
fi

PYTHONPATH=. python ./scripts/corpus.py
