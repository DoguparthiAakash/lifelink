.PHONY: install test lint build deploy destroy
install:
	pip install -r requirements-dev.txt
test:
	pytest -v
lint:
	cfn-lint template.yaml
build:
	sam build
deploy: build
	sam deploy --guided
destroy:
	sam delete
