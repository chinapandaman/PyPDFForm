build-all:
	bash ./scripts/build.sh

check-zlib:
	bash ./scripts/check_zlib.sh

test-all:
	bash ./scripts/test.sh

coverage-all:
	bash ./scripts/coverage.sh

linting:
	bash ./scripts/linting.sh

format-code:
	bash ./scripts/format.sh

generate-new-pdf-samples:
	bash ./scripts/new_pdf_samples.sh

compare-pdf-diffs:
	bash ./scripts/pdf_diffs.sh "$(BEFORE)" "$(AFTER)"

compare-pdf-diffs-acrobat:
	ACROBAT=true bash ./scripts/pdf_diffs.sh "$(BEFORE)" "$(AFTER)"

compare-widget-diffs:
	bash ./scripts/diff_widget.sh $(F1) $(F2) $(KEY) $(LV)

viewers:
	bash ./scripts/viewers.sh

corpus:
	bash ./scripts/corpus.sh

benchmark:
	bash ./scripts/benchmark.sh run $(ARGS)

compare-benchmarks:
	bash ./scripts/benchmark.sh compare $(BEFORE) $(AFTER)

serve-docs:
	bash ./scripts/serve_docs.sh

serve-files:
	bash ./scripts/http_server.sh

clean-temp:
	rm -f ./temp/*.pdf ./temp/*.png
	rm -rf ./temp/pdf_diffs ./temp/viewers-*/
