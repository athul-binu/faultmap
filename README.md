# FaultMap

An agent skill for simulating service outages and tracing their impact in interactive, offline reports.

Ask your coding agent **“What happens if Redis goes down in this repository?”** FaultMap models the application's dependencies and generates an HTML report. Select an outage to see what remains healthy, degrades, becomes unavailable, or might be affected. Use **Focus on trace** to follow a feature's dependency path back to the failed service.

## Demo

![FaultMap course demo showing a Redis outage, the affected PDF request, and the highlighted dependency path](docs/course-outage.gif)

[Download the offline course demo](course-app.html) and open it in a browser. In this fictional course platform, browsing can fall back to PostgreSQL when Redis is down, while new PDF jobs cannot enter the queue.

## Install the skill

Install from GitHub using the [Skills CLI](https://github.com/vercel-labs/skills#quick-start). Choose your coding agent when prompted.

```sh
npx skills add athul-binu/faultmap --skill faultmap
```

Then ask your agent:

> Use FaultMap to map this repository and show what happens if Redis goes down. Include the affected user features and the dependency paths behind each result.

The renderer requires Python 3.9 or newer. Install [Graphviz](https://graphviz.org/download/) and put `dot` on your PATH for the interactive graph. Without Graphviz, the report shows a selectable service list and impact paths. Install [PyYAML](https://pypi.org/project/PyYAML/) if you want to scan Docker Compose files.

## Run the example locally

From the repository root:

```sh
python3 skills/faultmap/scripts/faultmap.py render \
  skills/faultmap/assets/course.json --fail redis -o course-app.html
```

To start a new model from a Compose file:

```sh
python3 -m pip install PyYAML
python3 skills/faultmap/scripts/faultmap.py scan compose.yaml -o model.json
```

Review the draft against the app's runtime behavior. Add any user-facing operations and record the evidence or assumption for each dependency. Then render the reviewed model with `render model.json --fail <node-id> -o faultmap.html`.

## How to read a report

- **Required** dependencies pass the downstream impact through to the consumer.
- **Optional** dependencies cap the consumer's impact at degraded. Use them for a verified fallback or a usable partial result.
- **Unknown** dependencies show possible impact. The Compose scanner starts here because service references and startup ordering alone give no runtime guarantee.

FaultMap simulates one outage at a time. Results are predictions from the model. The scanner reads one Compose file and leaves deployment profiles, external files and variable substitutions unresolved. The report runs locally in the browser and does not contact services.

## Smoke tests

```sh
python3 -m unittest discover -s tests -v
```

Install PyYAML and Graphviz to exercise all paths. The tests cover Redis impact and its witness path, Compose discovery and uncertain dependencies, the service-list fallback, Graphviz output, and an invalid outage ID. GitHub Actions runs them on Python 3.9 and 3.13.

## License

[MIT](LICENSE)
