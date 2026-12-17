export COMPOSE_FILE := "docker-compose.yml"

## Just does not yet manage signals for subprocesses reliably, which can lead to unexpected behavior.
## Exercise caution before expanding its usage in production environments.
## For more information, see https://github.com/casey/just/issues/2473 .


# Default command to list all available commands.
default:
    @just --list

# build: Build python image.
build *args:
    @echo "Building python image..."
    @docker --context default compose build {{args}}

# up: Start up containers.
up:
    @echo "Starting up containers..."
    @docker --context default compose up -d --remove-orphans

# down: Stop containers.
down:
    @echo "Stopping containers..."
    @docker --context default compose down

# prune: Remove containers and their volumes.
prune *args:
    @echo "Killing containers and removing volumes..."
    @docker --context default compose down -v {{args}}

# logs: View container logs
logs *args:
    @docker --context default compose logs -f {{args}}

# manage: Executes `manage.py` command.
manage +args:
    @docker --context default compose run --rm web python ./manage.py {{args}}

# pytest: Run tests with pytest.
pytest *args:
    @docker --context default  compose run --rm web pytest {{args}}
