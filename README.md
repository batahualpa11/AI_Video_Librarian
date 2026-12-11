# api-service

A FastAPI-based microservice for the NYP Video Librarian project, now including SQS integration for background tasks.

## What changed recently

A CI/CD pipeline was added for this service. That surfaced a few gaps that had to be fixed along
the way, and added a couple of new pieces to the repo:

- **Fixed: missing `boto3` dependency.** `src/sqs_publisher.py` and `src/sqs_listener.py` import
  `boto3`, but it was never declared in `pyproject.toml`/`uv.lock`. A fresh `uv sync` would install
  fine but the app would crash on import the moment SQS code ran. Added `boto3` as a real
  dependency and regenerated `uv.lock`. Also added `pytest`, `httpx`, and `ruff` as dev
  dependencies (see [`pyproject.toml`](./pyproject.toml)'s `[dependency-groups]`).
- **Added: automated tests.** `tests/test_main.py` has two smoke tests covering `GET /` and
  `GET /healthz`. See [Testing](#testing) below for how they work and why they're written the way
  they are.
- **Added: `Dockerfile` and `.dockerignore`.** A multi-stage build so the service can be packaged
  as a container image and deployed to ECS. See [Building the Docker image](#building-the-docker-image).
- **Added: GitHub Actions CI/CD pipeline.** Lint + test on every push/PR, build + push + deploy on
  merges to `main`. See [CI/CD](#cicd) below for the full breakdown.
- **Found, not fixed: a graceful-shutdown bug.** See
  [Known issue affecting graceful shutdown](#known-issue-affecting-graceful-shutdown). This was
  discovered because it made the new tests hang, but fixing the underlying threading logic in
  `src/main.py` is a separate piece of work from the CI/CD setup.

## Prerequisites

- Python >= 3.13
- [uv](https://github.com/astral-sh/uv) (recommended)
- AWS credentials configured (e.g., via environment variables or `~/.aws/credentials`) for SQS access.
- [Docker](https://docs.docker.com/get-docker/) (optional, only needed to build/run the container image locally).

## Environment Variables

The following environment variables are required for SQS functionality:

- `SQS_PUB_QUEUE_URL`: The URL of the SQS queue for publishing messages.
- `SQS_SUB_QUEUE_URL`: The URL of the SQS queue for subscribing to messages.
- `AWS_REGION`: The AWS region where your SQS queues are located.

## Getting Started

### Installation

Install dependencies using `uv`:

```bash
uv sync
```

This installs both runtime dependencies (`fastapi`, `uvicorn`, `boto3`) and the dev dependency
group (`pytest`, `httpx`, `ruff`) used for testing and linting. Use `uv sync --no-dev` to skip the
dev group (this is what the Docker build does).

### Running the Application

Start the development server:

```bash
uv run uvicorn src.main:app --reload
```

The API will be available at `http://localhost:8000`. Note the import path is `src.main:app`, not
`main:app` — the app lives in the `src` package and `main.py` uses relative imports
(`from .sqs_publisher import ...`), so it must be run as part of that package.

The SQS publisher/listener background threads (started in `lifespan`, see
[Background Tasks](#background-tasks-sqs-publisher-and-listener)) only warn and skip if
`SQS_PUB_QUEUE_URL` / `SQS_SUB_QUEUE_URL` / `AWS_REGION` aren't set — the API itself still starts
and serves requests without them.

### Verifying the server is up

```bash
curl http://localhost:8000/          # {"message":"/"}
curl http://localhost:8000/healthz   # {"message":"healthz"}
```

## Testing

Tests live in [`tests/test_main.py`](./tests/test_main.py) and currently cover the two simplest
routes as smoke tests: `GET /` and `GET /healthz`, asserting a `200` response (and, for `/healthz`,
the exact JSON body).

Run them with:

```bash
uv run pytest -q
```

Lint with [`ruff`](https://docs.astral.sh/ruff/):

```bash
uv run ruff check .
```

Both commands are exactly what the CI pipeline runs on every push/PR — see [CI/CD](#cicd).

**Why the tests use a plain `TestClient(app)` instead of `with TestClient(app) as client:`.**
FastAPI/Starlette only run the app's `lifespan` (startup/shutdown) handlers when the client is used
as a context manager. This app's `lifespan` starts background threads that publish/listen on SQS
(`start_pubsub()` in `src/main.py`). Entering that context manager triggers `lifespan` shutdown when
the `with` block exits, which currently deadlocks — see
[Known issue affecting graceful shutdown](#known-issue-affecting-graceful-shutdown). Using the
plain (non-context-manager) form skips lifespan entirely: requests are routed directly, without
starting the SQS threads, which is both what avoids the deadlock and arguably what you want for
route-level smoke tests anyway. If tests are added later that need to exercise startup/shutdown
behavior directly, that underlying bug needs to be fixed first.

## Building the Docker image

The [`Dockerfile`](./Dockerfile) is a two-stage build:

1. **Builder stage** (`python:3.13-slim` + `uv`): copies `pyproject.toml`/`uv.lock` first and runs
   `uv sync --frozen --no-install-project --no-dev` so dependency installation is cached in its own
   Docker layer and only re-runs when dependencies actually change. Then it copies `src/` and runs
   `uv sync --frozen --no-dev` again to finish installing the project.
2. **Runtime stage**: a fresh `python:3.13-slim` image with just the built `/app` directory copied
   over (no `uv`, no build tools), running as a non-root `app` user.

The container starts the same way as local development, just without `--reload`:

```
CMD ["uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

To build and run it locally:

```bash
docker build -t api-service .
docker run --rm -p 8000:8000 \
  -e SQS_PUB_QUEUE_URL=... \
  -e SQS_SUB_QUEUE_URL=... \
  -e AWS_REGION=... \
  api-service
```

## API Endpoints

- `GET /`: Root endpoint, returns a simple message.
- `GET /healthz`: Health check endpoint.
- `POST /backup`: Triggers a test backup message to be published to the SQS queue.

## Background Tasks (SQS Publisher and Listener)

The application now includes background tasks managed by FastAPI's `lifespan` event:

-   **SQS Publisher**: A background thread starts on application startup, publishes a test message to the `SQS_PUB_QUEUE_URL`, and then exits.
-   **SQS Listener**: A background daemon thread continuously listens for messages on the `SQS_SUB_QUEUE_URL`. It processes incoming messages using a custom `MyMessageProcessor` and deletes them after processing.

### SQSMessagePublisher

Located in `src/sqs_publisher.py`, this class provides functionality to publish messages to an AWS SQS queue.

**Key Features:**
-   Initializes with a queue URL (from environment variable `SQS_PUB_QUEUE_URL` or constructor).
-   `publish_message(message_body, message_attributes)`: Sends a message to the configured SQS queue.

### SQSMessageListener

Located in `src/sqs_listener.py`, this class provides functionality to listen for and process messages from an AWS SQS queue.

**Key Features:**
-   Initializes with a queue URL (from environment variable `SQS_SUB_QUEUE_URL` or constructor) and AWS region.
-   `listen_for_messages(...)`: Polls the SQS queue for new messages.
-   `process_message(message)`: A placeholder method intended to be overridden by subclasses for custom message handling.
-   `delete_message(receipt_handle)`: Deletes a message from the queue after it has been processed.
-   `start_listening(...)`: Starts a continuous loop to listen for and process messages.

## CI/CD

GitHub Actions workflow: [`.github/workflows/ci-cd.yml`](.github/workflows/ci-cd.yml). It triggers
on every push and pull request targeting `main`, and runs three jobs in sequence, each gated on the
previous one succeeding (`needs:`):

### 1. `test` — runs on every push and PR to `main`

1. Checks out the repo.
2. Installs `uv` via `astral-sh/setup-uv` (with dependency caching enabled).
3. `uv sync --frozen` — installs runtime + dev dependencies exactly as pinned in `uv.lock`
   (`--frozen` means it fails instead of silently updating the lockfile if `pyproject.toml` and
   `uv.lock` are out of sync).
4. `uv run ruff check .` — lint.
5. `uv run pytest -q` — the smoke tests described in [Testing](#testing).

If any of these fail, the workflow stops here — nothing gets built or deployed.

### 2. `build-and-push` — only on a push to `main` (not on PRs)

Gated with `if: github.event_name == 'push' && github.ref == 'refs/heads/main'`, and `needs: test`.

1. Checks out the repo.
2. Assumes an AWS IAM role via OpenID Connect (`aws-actions/configure-aws-credentials`) — no
   long-lived AWS access keys are stored in GitHub.
3. Logs in to Amazon ECR (`aws-actions/amazon-ecr-login`).
4. Builds the image from the `Dockerfile` and tags it two ways: the commit SHA (`github.sha`) for
   traceability, and `latest`. Pushes both tags to ECR.
5. Exposes the SHA-tagged image URI as a job output, consumed by the `deploy` job — this is what
   guarantees the ECS deployment uses the exact image that was just built and tested, not whatever
   `latest` happens to point to at deploy time.

### 3. `deploy` — only after `build-and-push` succeeds

Runs under the `production` GitHub Environment (so required reviewers/approval gates can be added
in repo settings without touching the workflow file).

1. Assumes the AWS role again (each job runs on a fresh runner, so credentials don't carry over).
2. Downloads the **currently registered** ECS task definition for the target family
   (`aws ecs describe-task-definition`) — the pipeline doesn't keep a copy of the task definition
   in the repo, so it always starts from whatever is live and only patches the image.
3. `aws-actions/amazon-ecs-render-task-definition` swaps in the new image URI for the named
   container, producing a new task definition JSON.
4. `aws-actions/amazon-ecs-deploy-task-definition` registers that as a new revision and updates the
   ECS service to use it, waiting (`wait-for-service-stability: true`) until the rollout is healthy
   before the job — and the workflow — is considered successful.

### One-time AWS/GitHub setup required

The pipeline assumes the ECR repo, ECS cluster/service, and task definition already exist (this
repo doesn't provision infrastructure). Before the deploy job can run:

1. Create an IAM OIDC identity provider for `token.actions.githubusercontent.com` (if the AWS
   account doesn't already have one) and an IAM role that trusts it, scoped to this repo. Grant it
   permissions for ECR push and `ecs:DescribeTaskDefinition` / `RegisterTaskDefinition` /
   `UpdateService` on the target cluster/service.
2. In the GitHub repo settings, set:
   - **Secrets**: `AWS_ROLE_TO_ASSUME` (the IAM role ARN from step 1)
   - **Variables**: `AWS_REGION`, `ECR_REPOSITORY`, `ECS_CLUSTER`, `ECS_SERVICE`,
     `ECS_TASK_DEFINITION_FAMILY`, `CONTAINER_NAME`
3. Create a `production` GitHub Environment (used by the `deploy` job) if you want required
   reviewers/approval gates on deploys.

### Known issue affecting graceful shutdown

`lifespan()` in `src/main.py` calls `task.cancel()` on a task wrapping
`asyncio.to_thread(start_pubsub)`, but `start_pubsub`'s listener loop
(`while True: time.sleep(1)`) runs in a real OS thread that cancellation cannot interrupt — the
`await task` in the shutdown path can hang indefinitely. This currently only surfaces if the
process needs to shut down cleanly (e.g. `uvicorn`'s SIGTERM handling during an ECS rolling
deploy/scale-in), where it may force a hard kill after the stop timeout instead of shutting down
gracefully. Worth fixing separately from this CI/CD setup.

## Documentation

Once the server is running, you can access the interactive API documentation:

- Swagger UI: [http://localhost:8000/docs](http://localhost:8000/docs)
- Redoc: [http://localhost:8000/redoc](http://localhost:8000/redoc)

Documentation assets can be found in the [`docs/`](./docs) folder.
