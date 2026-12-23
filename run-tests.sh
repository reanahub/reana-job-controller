#!/usr/bin/env bash
#
# This file is part of REANA.
# Copyright (C) 2017, 2018, 2020, 2021, 2022, 2023, 2024, 2025, 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

set -o errexit
set -o nounset

# Output helpers shared by all REANA shell scripts; keep them identical.
# shellcheck disable=SC2329
{
    if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then STDOUT_COLOUR=true; else STDOUT_COLOUR=false; fi
    if [ -t 2 ] && [ -z "${NO_COLOR:-}" ]; then STDERR_COLOUR=true; else STDERR_COLOUR=false; fi

    print_arrow() {
        if [ "$STDOUT_COLOUR" = true ]; then
            printf '\033[%s;1m==>\033[0m \033[1m%s\033[0m\n' "$1" "$2"
        else
            printf '==> %s\n' "$2"
        fi
    }

    print_label() {
        if [ "$STDERR_COLOUR" = true ]; then
            printf '\033[%s;1m%s:\033[0m %s\n' "$1" "$2" "$3" >&2
        else
            printf '%s: %s\n' "$2" "$3" >&2
        fi
    }

    print_heading() { print_arrow 34 "$*"; }
    print_command() { print_arrow 32 "$*"; }
    print_success() { printf '%s\n' "$*"; }
    print_warning() { print_label 33 Warning "$*"; }
    print_error() { print_label 31 Error "$*"; }

    format_command() {
        local arg display="" quote="'" escaped="'\\''"
        for arg in "$@"; do
            case $arg in
            "{}") ;;
            "" | *[!A-Za-z0-9_./=:,+@%-]*)
                arg="'${arg//$quote/$escaped}'"
                ;;
            esac
            display="$display $arg"
        done
        printf '%s' "${display# }"
    }

    # Not for shell functions (set -e does not apply inside them) or captured
    # output (announce such commands with print_command instead).
    run_cmd() {
        local display status=0
        display=$(format_command "$@")
        print_command "$display"
        "$@" || status=$?
        if [ "$status" -ne 0 ]; then
            print_error "Command \`$display\` exited with status $status."
        fi
        return "$status"
    }
}

COMPONENT_NAME=reana-job-controller
DOCKER_IMAGE_NAME=docker.io/reanahub/$COMPONENT_NAME
PLATFORM="$(python3 -c 'import platform; print(platform.system())')"

# Verify that db container is running before continuing
_check_ready() {
    RETRIES=40
    while ! $2; do
        echo "Waiting for $1, $((RETRIES--)) remaining attempts..."
        sleep 2
        if [ $RETRIES -eq 0 ]; then
            print_error "Cannot reach $1."
            exit 1
        fi
    done
}

_db_check() {
    docker exec --user postgres postgres__reana-job-controller bash -c "pg_isready" &>/dev/null
}

clean_old_db_container() {
    OLD="$(docker ps --all --quiet --filter=name=postgres__reana-job-controller)"
    if [ -n "$OLD" ]; then
        print_command "docker rm -f postgres__reana-job-controller"
        docker rm -f postgres__reana-job-controller >/dev/null 2>&1 || true
    fi
}

start_db_container() {
    run_cmd docker run --rm --name postgres__reana-job-controller -p 5432:5432 -e POSTGRES_PASSWORD=mysecretpassword -d docker.io/library/postgres:18.6
    _check_ready "Postgres" _db_check
    db_container_ip=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' postgres__reana-job-controller)
    if [[ -z $db_container_ip ]]; then
        # container does not have an IP when using podman
        db_container_ip="localhost"
    fi
    export REANA_SQLALCHEMY_DATABASE_URI=postgresql+psycopg2://postgres:mysecretpassword@$db_container_ip/postgres
}

stop_db_container() {
    run_cmd docker stop postgres__reana-job-controller
}

docker_build() {
    print_heading "Building Docker image"
    run_cmd docker build -t $DOCKER_IMAGE_NAME .
}

docs_openapi() {
    print_heading "Checking OpenAPI specification"
    run_cmd env FLASK_APP=reana_job_controller/app.py flask openapi create openapi.json
    run_cmd diff -q -w openapi.json docs/openapi.json
    rm openapi.json
}

docs_sphinx() {
    print_heading "Building Sphinx documentation"
    run_cmd sphinx-build -qnN docs docs/_build/html
}

format_black() {
    print_heading "Checking Python formatting"
    run_cmd black --check .
}

format_prettier() {
    print_heading "Checking formatting of Markdown and other files"
    run_cmd prettier -c .
}

format_shfmt() {
    print_heading "Checking shell script formatting"
    run_cmd shfmt -d .
}

lint_commitlint() {
    print_heading "Linting commit messages"
    from=${2:-master}
    to=${3:-HEAD}
    pr=${4:-[0-9]+}
    if [ -n "${4:-}" ]; then
        pr_missing="Headline does not end with '(#$4)'"
    else
        pr_missing="Headline does not end with a PR number"
    fi
    if command -v commitlint >/dev/null 2>&1; then
        run_cmd commitlint --from="$from" --to="$to"
    else
        run_cmd npx commitlint --from="$from" --to="$to"
    fi
    print_heading "Checking PR numbers and merge commits in $from..$to"
    found=0
    while IFS= read -r line; do
        commit_hash=$(echo "$line" | cut -d ' ' -f 1)
        commit_title=$(echo "$line" | cut -d ' ' -f 2-)
        commit_number_of_parents=$(git rev-list --parents "$commit_hash" -n1 | awk '{print NF-1}')
        # (i) skip checking release commits generated by Release Please
        if [ "$commit_number_of_parents" -le 1 ] && echo "$commit_title" | grep -qE "^chore\(.*\): release"; then
            continue
        fi
        # (ii) check presence of PR number
        if ! echo "$commit_title" | grep -qE "\(#$pr\)$"; then
            print_error "$pr_missing: $commit_title"
            found=1
        fi
        # (iii) check absence of merge commits in feature branches
        if [ "$commit_number_of_parents" -gt 1 ]; then
            if echo "$commit_title" | grep -qE "^chore\(.*\): merge "; then
                break # skip checking maint-to-master merge commits
            else
                print_error "Merge commits are not allowed in feature branches: $commit_title"
                found=1
            fi
        fi
    done < <(git log "$from..$to" --format="%H %s")
    if [ $found -gt 0 ]; then
        exit 1
    fi
}

lint_flake8() {
    print_heading "Linting Python code"
    run_cmd flake8 .
}

lint_hadolint() {
    print_heading "Linting Dockerfiles"
    print_command "docker run -i --rm docker.io/hadolint/hadolint:v2.12.0 <Dockerfile"
    docker run -i --rm docker.io/hadolint/hadolint:v2.12.0 <Dockerfile
}

lint_jsonlint() {
    print_heading "Linting JSON files"
    run_cmd find . -name "*.json" -exec jsonlint -q {} \+
}

lint_manifest() {
    print_heading "Checking Python manifest"
    run_cmd check-manifest
}

lint_markdownlint() {
    print_heading "Linting Markdown files"
    run_cmd markdownlint-cli2 "**/*.md" -i "node_modules/**"
}

lint_pydocstyle() {
    print_heading "Linting Python docstrings"
    run_cmd pydocstyle reana_job_controller
}

lint_shellcheck() {
    print_heading "Linting shell scripts"
    run_cmd find . -name "*.sh" -exec shellcheck {} \+
}

lint_yamllint() {
    print_heading "Linting YAML files"
    run_cmd yamllint .
}

python_tests() {
    print_heading "Running Python tests"
    clean_old_db_container
    start_db_container
    trap clean_old_db_container SIGINT SIGTERM SIGSEGV ERR
    run_cmd pytest
    stop_db_container
    trap - SIGINT SIGTERM SIGSEGV ERR
}

all() {
    docker_build
    docs_openapi
    docs_sphinx
    format_black
    format_prettier
    format_shfmt
    lint_commitlint
    lint_flake8
    lint_hadolint
    lint_jsonlint
    lint_manifest
    lint_markdownlint
    lint_pydocstyle
    lint_shellcheck
    lint_yamllint
    python_tests
    print_success "All checks passed."
}

all_darwin() {
    # Python tests and documentation checks are run inside the Docker
    # container because there is no HTCondor Python package for MacOS.
    docker_build
    format_black
    format_prettier
    format_shfmt
    lint_commitlint
    lint_flake8
    lint_hadolint
    lint_jsonlint
    lint_manifest
    lint_markdownlint
    lint_pydocstyle
    lint_shellcheck
    lint_yamllint
    clean_old_db_container
    start_db_container
    RUN_TESTS_INSIDE_DOCKER="
    cd $COMPONENT_NAME &&
    apt update && apt-get -y install libkrb5-dev git &&
    pip install --upgrade --ignore-installed pip 'setuptools<81' py &&
    pip install -r requirements.txt &&
    pip install -e .[all] && # Install test dependencies
    export REANA_SQLALCHEMY_DATABASE_URI=$REANA_SQLALCHEMY_DATABASE_URI &&
    RUN_TESTS_NESTED=1 ./run-tests.sh --docs-openapi --docs-sphinx &&
    pytest"
    print_heading "Running documentation checks and Python tests in Docker"
    docker run --user root -v "$(pwd)"/..:/code -ti $DOCKER_IMAGE_NAME bash -c "eval $RUN_TESTS_INSIDE_DOCKER"
    stop_db_container
    print_success "All checks passed."
}

run_all() {
    case $PLATFORM in
    Darwin*) all_darwin ;;
    *) all ;;
    esac
}

help() {
    echo "Usage: $0 [options]"
    echo "Run the given checks in order; use --all alone and --lint-commitlint last."
    echo "Options:"
    echo "  --all                  Perform all checks [default]"
    echo "  --docker-build         Check Docker build"
    echo "  --docs-openapi         Check OpenAPI specification"
    echo "  --docs-sphinx          Check Sphinx docs build"
    echo "  --format-black         Check formatting of Python code"
    echo "  --format-prettier      Check formatting of Markdown etc files"
    echo "  --format-shfmt         Check formatting of shell scripts"
    echo "  --help                 Display this help message"
    echo "  --lint-commitlint      Check linting of commit messages"
    echo "  --lint-flake8          Check linting of Python code"
    echo "  --lint-hadolint        Check linting of Dockerfiles"
    echo "  --lint-jsonlint        Check linting of JSON files"
    echo "  --lint-manifest        Check linting of Python manifest"
    echo "  --lint-markdownlint    Check linting of Markdown files"
    echo "  --lint-pydocstyle      Check linting of Python docstrings"
    echo "  --lint-shellcheck      Check linting of shell scripts"
    echo "  --lint-yamllint        Check linting of YAML files"
    echo "  --python-tests         Check Python test suite"
}

if [ $# -eq 0 ] || [ "$*" = --all ]; then
    run_all
    exit 0
fi

while [ $# -gt 0 ]; do
    case $1 in
    --help)
        help
        exit 0
        ;;
    --docker-build) docker_build ;;
    --docs-openapi) docs_openapi ;;
    --docs-sphinx) docs_sphinx ;;
    --format-black) format_black ;;
    --format-prettier) format_prettier ;;
    --format-shfmt) format_shfmt ;;
    --lint-commitlint)
        # Takes the remaining arguments: FROM, TO and PR number.
        if [ $# -gt 4 ] || [[ ${2-} == --* || ${3-} == --* || ${4-} == --* ]]; then
            print_error "Use --lint-commitlint last, followed only by FROM, TO and PR."
            exit 1
        fi
        lint_commitlint "$@"
        break
        ;;
    --lint-flake8) lint_flake8 ;;
    --lint-hadolint) lint_hadolint ;;
    --lint-jsonlint) lint_jsonlint ;;
    --lint-manifest) lint_manifest ;;
    --lint-markdownlint) lint_markdownlint ;;
    --lint-pydocstyle) lint_pydocstyle ;;
    --lint-shellcheck) lint_shellcheck ;;
    --lint-yamllint) lint_yamllint ;;
    --python-tests) python_tests ;;
    *)
        print_error "Invalid argument '$1'."
        help >&2
        exit 1
        ;;
    esac
    shift
done
# all_darwin runs some checks in Docker and confirms success itself.
if [ -z "${RUN_TESTS_NESTED:-}" ]; then
    print_success "All checks passed."
fi
