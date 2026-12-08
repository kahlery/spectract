"""Command line interface.

    spectract analyze <bundle> [--level 0|20|40|60|80|100] [--llm none|anthropic|ollama] [--json]
    spectract evaluate [--llm none] [--baseline-ai] [--dataset DIR] [--no-exec] [--no-mutation] [--docker-memory 3g]
    spectract qualify [--llm custom|openrouter|anthropic|ollama|file] [--base-url URL --model NAME] [--json]
    spectract import-git --repo PATH --base REV --head REV --spec-dir specs/001-x --out BUNDLE
    spectract import-swebench --instances 30 --submissions NAME[,NAME] --out DIR [--repos-cache DIR] [--balanced]
    spectract serve [--port 8000]
"""

from __future__ import annotations

import argparse
import sys

from .decision import decide, resolve_level


def _docker_env(args) -> None:
    """Pass the Docker execution settings (SWE-bench bundles) to the checks through the environment."""
    import os

    for flag, var in (("docker_cpus", "SPECTRACT_DOCKER_CPUS"), ("docker_memory", "SPECTRACT_DOCKER_MEMORY"),
                      ("docker_pids", "SPECTRACT_DOCKER_PIDS"), ("docker_timeout", "SPECTRACT_DOCKER_TIMEOUT"),
                      ("test_timeout", "SPECTRACT_DOCKER_TEST_TIMEOUT"), ("mutation_max", "SPECTRACT_MUTATION_MAX_DOCKER"),
                      ("static_timeout", "SPECTRACT_STATIC_TIMEOUT")):
        value = getattr(args, flag, None)
        if value is not None:
            os.environ[var] = str(value)
    if getattr(args, "no_mutation", False):
        os.environ["SPECTRACT_DOCKER_MUTATION"] = "0"
    if getattr(args, "no_docker", False):
        os.environ["SPECTRACT_DOCKER"] = "0"


def _add_docker_flags(p) -> None:
    g = p.add_argument_group("execution of SWE-bench bundles in their Docker instance image")
    g.add_argument("--docker-cpus", help="--cpus per container (default 2)")
    g.add_argument("--docker-memory", help="--memory per container (default 3g)")
    g.add_argument("--docker-pids", type=int, help="--pids-limit per container (default 512)")
    g.add_argument("--docker-timeout", type=int, help="seconds per container run (default 1800)")
    g.add_argument("--test-timeout", type=int, help="seconds per test command in the container (default 900)")
    g.add_argument("--mutation-max", type=int, help="most mutants per bundle in Docker (default 20)")
    g.add_argument("--no-mutation", action="store_true", help="skip mutation testing in Docker (much faster)")
    g.add_argument("--no-docker", action="store_true", help="ignore swebench.yaml and use the plain pytest runner")
    g.add_argument("--static-timeout", type=int, help="seconds for one ruff/mypy run (default 120)")


def _analyze(args) -> int:
    from .pipeline import analyze

    _docker_env(args)

    report = analyze(args.bundle, llm_provider=args.llm, use_cache=not args.no_cache, execute_code=not args.no_exec)
    analysis = decide(report, args.level)
    if args.json:
        print(analysis.model_dump_json(indent=2))
    else:
        print(analysis.summary_markdown)
    if args.fail_on_judge and analysis.merge_recommendation == "JUDGE":
        return 2
    return 0


def _evaluate(args) -> int:
    from pathlib import Path

    from .evaluation import run_evaluation

    _docker_env(args)
    results = run_evaluation(llm_provider=args.llm, baseline_ai=args.baseline_ai, use_cache=not args.no_cache,
                             dataset_dir=Path(args.dataset) if args.dataset else None,
                             execute_code=not args.no_exec, results_name=args.results_name)
    print(results["markdown"])
    return 0


def _qualify(args) -> int:
    import json
    import os
    from pathlib import Path

    from .llm import get_llm
    from .qualify import qualify, to_markdown

    for flag, var in (("base_url", "SPECTRACT_CUSTOM_LLM_URL"), ("model", "SPECTRACT_CUSTOM_LLM_MODEL"),
                      ("link_model", "SPECTRACT_CUSTOM_LLM_LINK_MODEL"), ("json_mode", "SPECTRACT_CUSTOM_LLM_JSON_MODE")):
        if getattr(args, flag, None):
            os.environ[var] = getattr(args, flag)
    llm = get_llm(args.llm or ("custom" if args.base_url else None))
    if llm is None:
        print("No LLM configured: pass --llm (and for a custom server --base-url and --model).", file=sys.stderr)
        return 1

    def progress(done: int, total: int, current: str) -> None:
        if current:
            print(f"[{done + 1}/{total}] {current}", file=sys.stderr, flush=True)

    result = qualify(llm, dataset_dir=Path(args.dataset) if args.dataset else None, progress=progress)
    print(json.dumps(result, indent=2) if args.json else to_markdown(result))
    return 0


def _import_git(args) -> int:
    from .importers import import_git

    path = import_git(args.repo, args.base, args.head, args.spec_dir, args.out, args.requirements, args.regression)
    print(f"bundle written to {path}")
    return 0


def _import_swebench(args) -> int:
    from .swebench import import_swebench

    def _split(value):
        return [x.strip() for x in value.split(",") if x.strip()] if value else None

    results = import_swebench(
        args.instances, _split(args.submissions), args.out, repos_cache=args.repos_cache, cache_dir=args.cache_dir,
        answers=args.answers, balanced=args.balanced, seed=args.seed, dataset_file=args.dataset_file,
        predictions=_split(args.predictions), results=_split(args.results), tree=args.tree, force=args.force,
        repo_url_template=args.repo_url)
    counts: dict[str, int] = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    print("done: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())))
    return 1 if counts.get("error") and not (counts.get("built") or counts.get("exists")) else 0


def _level(value: str) -> int:
    try:
        return resolve_level(value)
    except KeyError as exc:
        raise argparse.ArgumentTypeError(str(exc.args[0])) from None


def _serve(args) -> int:
    import uvicorn

    uvicorn.run("spectract.api:app", host=args.host, port=args.port, reload=False)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="spectract", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("analyze", help="analyze one merge-request bundle")
    p.add_argument("bundle")
    p.add_argument("--level", "--profile", dest="level", default="60", type=_level,
                   help="strictness 0, 20, 40, 60, 80 or 100 (default 60); lean, balanced, strict mean 20, 60, 100")
    p.add_argument("--llm", default=None,
                   help="none | openai | vllm | custom | openrouter | anthropic | ollama | file | auto (default: env SPECTRACT_LLM_PROVIDER)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--fail-on-judge", action="store_true", help="exit code 2 if any artifact must be judged (CI)")
    p.add_argument("--no-exec", action="store_true", help="never run the merge request's code (static evidence only)")
    _add_docker_flags(p)
    p.set_defaults(func=_analyze)

    p = sub.add_parser("evaluate", help="run the planted-defect evaluation for all strictness levels and baselines")
    p.add_argument("--llm", default=None)
    p.add_argument("--baseline-ai", action="store_true", help="also run the single-AI-reviewer baseline (needs an LLM)")
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--dataset", help="directory of bundles with ground_truth.yaml (default: the planted-defect set)")
    p.add_argument("--no-exec", action="store_true", help="never run the bundles' code (static evidence only)")
    p.add_argument("--results-name", default="latest", help="file name of the results in eval/results/")
    _add_docker_flags(p)
    p.set_defaults(func=_evaluate)

    p = sub.add_parser("qualify", help="measure how well an LLM does the LLM checks and which strictness levels it suits")
    p.add_argument("--llm", default=None, help="custom | openrouter | anthropic | ollama | file (default: env, or "
                                                 "custom when --base-url is given)")
    p.add_argument("--base-url", help="custom OpenAI-compatible server, e.g. http://localhost:8000/v1 "
                                      "(key: env SPECTRACT_CUSTOM_LLM_KEY)")
    p.add_argument("--model", help="model name for the checks on the custom server")
    p.add_argument("--link-model", help="model for confirming requirement links (default: --model)")
    p.add_argument("--json-mode", choices=["json_schema", "json_object", "prompt"], help="how JSON is requested")
    p.add_argument("--dataset", help="directory with the planted-defect bundles (default: dataset/generated)")
    p.add_argument("--json", action="store_true", help="print the full result as JSON")
    p.set_defaults(func=_qualify)

    p = sub.add_parser("import-git", help="build a bundle from a git repository with Spec Kit artifacts")
    p.add_argument("--repo", required=True)
    p.add_argument("--base", required=True)
    p.add_argument("--head", required=True)
    p.add_argument("--spec-dir", required=True, help="e.g. specs/001-feature (Spec Kit layout)")
    p.add_argument("--requirements", help="markdown file with the human-written business requirements (BR-n)")
    p.add_argument("--regression", help="directory with tests of earlier requirements")
    p.add_argument("--out", required=True)
    p.set_defaults(func=_import_git)

    p = sub.add_parser("import-swebench", help="build bundles from SWE-bench Verified instances and agent patches")
    p.add_argument("--instances", required=True, help="comma-separated instance ids, or a number to sample")
    p.add_argument("--submissions", required=True,
                   help="comma-separated SWE-bench/experiments submissions, e.g. 20250225_sweagent_claude-3-7-sonnet")
    p.add_argument("--out", required=True, help="directory for the bundles")
    p.add_argument("--repos-cache", help="cache of upstream repositories (default: <out>/../.spectract-swebench-cache/repos)")
    p.add_argument("--cache-dir", help="cache of downloads (default: <out>/../.spectract-swebench-cache)")
    p.add_argument("--answers", help="answer key directory, outside --out (default: <out>-answer-key)")
    p.add_argument("--balanced", action=argparse.BooleanOptionalAction, default=True,
                   help="sample resolved and unresolved pairs evenly (default on)")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--dataset-file", help="local JSON/JSONL copy of the dataset instead of Hugging Face")
    p.add_argument("--predictions", help="local all_preds.jsonl/preds.json per submission (comma-separated, same order)")
    p.add_argument("--results", help="local results.json/per_instance_details.json per submission (same order)")
    p.add_argument("--tree", choices=["full", "touched"], default="full",
                   help="full: whole repository in base/ and repo/; touched: only the files the patch changes")
    p.add_argument("--force", action="store_true", help="rebuild bundles that already exist")
    p.add_argument("--repo-url", default="https://github.com/{repo}.git", help="clone URL template (mirror, tests)")
    p.set_defaults(func=_import_swebench)

    p = sub.add_parser("serve", help="start the API server")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8000)
    p.set_defaults(func=_serve)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
