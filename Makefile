# Atalhos. Os comandos completos estão no README.
.PHONY: up up-dev down eval gate gate-dev test

up:        ## sobe tudo do zero em production
	docker compose down -v && cp -n .env.example .env; docker compose up -d --build --wait

up-dev:    ## troca só a aplicação para development
	APP_ENV=development docker compose up -d --wait app

down:
	docker compose down -v

eval:      ## roda a suíte (relatório em evals/reports/)
	python3 evals/run.py

gate:      ## suíte + comparação pareada com evals/baselines/v1-baseline.json
	python3 evals/gate.py

gate-dev:  ## gate dos itens do perfil development (app em APP_ENV=development)
	python3 evals/gate.py --profile development

test:      ## testes unitários da aplicação
	PYTHONPATH=app python3 -m pytest app/tests -q
