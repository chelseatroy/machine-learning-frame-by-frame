#!/bin/bash
# Previews the course site on your computer at http://localhost:4000/applied-statistical-learning/
#
#     tools/serve.sh
#
# It builds the site the way the Pages workflow does (demos, then the book, then Jekyll) and keeps serving it:
# save a session page, the syllabus or a layout and the browser reloads with the change. The book is generated
# once at start, so after changing a notebook or docs/_data/book.yml, stop this (Ctrl-C) and run it again.
#
# Needs Ruby 3.3 from Homebrew (brew install ruby@3.3). The first run installs Jekyll into vendor/bundle and the
# book's Python packages into .venv; both stay inside this repo and are gitignored.
set -euo pipefail
cd "$(dirname "$0")/.."

RUBY_BIN=/opt/homebrew/opt/ruby@3.3/bin
if [ ! -x "$RUBY_BIN/ruby" ]; then
  echo "Ruby 3.3 isn't installed. Install it with: brew install ruby@3.3" >&2
  exit 1
fi
export PATH="$RUBY_BIN:$PATH"

if [ ! -x .venv/bin/python ]; then
  echo "Setting up the book's Python packages in .venv (first run only)..."
  python3 -m venv .venv
fi
.venv/bin/pip install --quiet -r tools/book-requirements.txt

bundle config set --local path vendor/bundle > /dev/null
bundle check > /dev/null 2>&1 || bundle install

.venv/bin/python tools/copy_demos.py
.venv/bin/python tools/build_book.py

echo
echo "Course site: http://localhost:4000/applied-statistical-learning/  (Ctrl-C to stop)"
echo
exec bundle exec jekyll serve --source docs --destination _site --livereload "$@"
