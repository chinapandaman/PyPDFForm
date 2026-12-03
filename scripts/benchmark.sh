if [ "$PYPDFFORM_ENV" != "container" ]; then
  source "./venv/bin/activate"
fi

export PYTHONPATH=.
python ./scripts/benchmark.py "$@"
