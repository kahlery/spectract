"""Command line interface.

    spectract analyze <bundle> [--profile balanced] [--llm none|anthropic|ollama] [--json]
    spectract evaluate [--llm none] [--baseline-ai]
    spectract import-git --repo PATH --base REV --head REV --spec-dir specs/001-x --out BUNDLE
    spectract serve [--port 8000]
"""

from __future__ import annotations

import argparse
import sys

from .decision import decide, load_profiles


def _analyze(args) -> int:
    from .pipeline import analyze

    report = analyze(args.bundle, llm_provider=args.llm, use_cache=not args.no_cache)
    analysis = decide(report, args.profile)
    if args.json:
        print(analysis.model_dump_json(indent=2))
    else:
        print(analysis.summary_markdown)
    if args.fail_on_judge and analysis.merge_recommendation == "JUDGE":
        return 2
    return 0


def _evaluate(args) -> int:
    from .evaluation import run_evaluation

    results = run_evaluation(llm_provider=args.llm, baseline_ai=args.baseline_ai, use_cache=not args.no_cache)
    print(results["markdown"])
    return 0


def _import_git(args) -> int:
    from .importers import import_git

    path = import_git(args.repo, args.base, args.head, args.spec_dir, args.out, args.requirements, args.regression)
    print(f"bundle written to {path}")
    return 0


def _serve(args) -> int:
    import uvicorn

    uvicorn.run("spectract.api:app", host=args.host, port=args.port, reload=False)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="spectract", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("analyze", help="analyze one merge-request bundle")
    p.add_argument("bundle")
    p.add_argument("--profile", default="balanced", choices=list(load_profiles()))
    p.add_argument("--llm", default=None, help="none | openai | vllm | openrouter | anthropic | ollama | auto (default: env SPECTRACT_LLM_PROVIDER)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--fail-on-judge", action="store_true", help="exit code 2 if any artifact must be judged (CI)")
    p.set_defaults(func=_analyze)

    p = sub.add_parser("evaluate", help="run the planted-defect evaluation for all profiles and baselines")
    p.add_argument("--llm", default=None)
    p.add_argument("--baseline-ai", action="store_true", help="also run the single-AI-reviewer baseline (needs an LLM)")
    p.add_argument("--no-cache", action="store_true")
    p.set_defaults(func=_evaluate)

    p = sub.add_parser("import-git", help="build a bundle from a git repository with Spec Kit artifacts")
    p.add_argument("--repo", required=True)
    p.add_argument("--base", required=True)
    p.add_argument("--head", required=True)
    p.add_argument("--spec-dir", required=True, help="e.g. specs/001-feature (Spec Kit layout)")
    p.add_argument("--requirements", help="markdown file with the human-written business requirements (BR-n)")
    p.add_argument("--regression", help="directory with tests of earlier requirements")
    p.add_argument("--out", required=True)
    p.set_defaults(func=_import_git)

    p = sub.add_parser("serve", help="start the API server")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8000)
    p.set_defaults(func=_serve)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
