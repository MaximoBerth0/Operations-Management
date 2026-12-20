"""Static checks for the module boundaries documented in CLAUDE.md and docs/architecture.md.

Stdlib only, reads source with `ast`, never imports the app. Prints one
`path:line [RULE] message` per violation and exits 1 if there is any.

    python3 scripts/check_architecture.py

R1  a module imports another module's repository only through the known exceptions
R2  routers never import a repository, not even their own module's
R3  no new repository commits; the ones that already do are listed in COMMITTING_REPOSITORIES
R4  services and repositories never import fastapi or starlette
R5  infra/, common/ and observability/ import no feature module, except the known ones
R6  only infra/llm/client.py imports the Anthropic SDK, only infra/ imports boto3
R7  nothing but main.py imports assistant; inventory never imports orders, except the
    reservation model
R8  only dependencies.py wires the worker into a feature module
R9  the reservation methods of InventoryService never commit, the order owns the transaction
R10 every FOR UPDATE read sets populate_existing, or it returns stale values

The exception lists describe the code as it is. Shrink them, do not grow them to make a
violation go away.
"""

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
SHARED = {"infra", "common", "observability"}
HTTP_PACKAGES = {"fastapi", "starlette"}
MODEL_REGISTRY = "app/infra/database/registry.py"
LLM_CLIENT = "app/infra/llm/client.py"
INVENTORY_SERVICE = "app/inventory/services/inventory_service.py"
RESERVATION_MODEL = "app/inventory/models/reservation.py"

# (importing module, repository module, class)
REPOSITORY_EXCEPTIONS = {
    ("auth", "app.users.repository", "UserRepository"),
    ("worker", "app.inventory.repositories.stock_repo", "StockRepository"),
    ("worker", "app.users.repository", "UserRepository"),
}
COMMITTING_REPOSITORIES = {
    "app/auth/repositories/password_reset.py",
    "app/auth/repositories/refresh_token.py",
    "app/inventory/repositories/category_repo.py",
    "app/inventory/repositories/location_repo.py",
    "app/inventory/repositories/product_repo.py",
    "app/orders/repository.py",
    "app/users/repository.py",
}
# (shared file, feature module it imports)
SHARED_EXCEPTIONS = {
    ("app/infra/rate_limit/dependencies.py", "app.auth.exceptions"),
    ("app/infra/security/tokens.py", "app.auth.exceptions"),
}


def layer(module: str) -> str | None:
    """repository, router, service or model, from the module path alone."""
    for part in reversed(module.split(".")[2:]):
        if "repositor" in part or part.endswith("_repo"):
            return "repository"
        if part in ("router", "routers"):
            return "router"
        if part in ("service", "services") or part.endswith("_service"):
            return "service"
        if part in ("model", "models"):
            return "model"
    return None


def is_module(dotted: str) -> bool:
    path = ROOT.joinpath(*dotted.split("."))
    return path.with_suffix(".py").is_file() or path.is_dir()


def imports(
    tree: ast.AST, module: str, is_package: bool
) -> Iterator[tuple[int, str, str | None]]:
    """(line, target module, imported name), `from a import b` resolved to a.b when b is a module."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name, None
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = module.split(".") + (["__init__"] if is_package else [])
                parent = parts[: -node.level]
                base = ".".join(parent + ([base] if base else []))
            for alias in node.names:
                full = f"{base}.{alias.name}"
                if full.startswith("app.") and is_module(full):
                    yield node.lineno, full, None
                else:
                    yield node.lineno, base, alias.name


def method_calls(tree: ast.AST, name: str) -> Iterator[ast.Call]:
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == name
        ):
            yield node


def populates_existing(statement: ast.AST) -> bool:
    return any(
        keyword.arg == "populate_existing"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value is True
        for call in method_calls(statement, "execution_options")
        for keyword in call.keywords
    )


def check_imports(
    rel: str, owner: str | None, own_layer: str | None, features: set[str], found
) -> Iterator[tuple[int, str, str]]:
    for line, target, name in found:
        top = target.split(".")[0]
        if top in HTTP_PACKAGES and own_layer in ("service", "repository"):
            yield line, "R4", f"{own_layer} imports {top}, raise an AppError instead"
        if top == "anthropic" and rel != LLM_CLIENT:
            yield (
                line,
                "R6",
                "the Anthropic SDK is only imported by infra/llm/client.py",
            )
        if top in ("boto3", "botocore") and owner != "infra":
            yield line, "R6", f"{top} is only imported under infra/"
        if top != "app" or len(target.split(".")) < 2:
            continue
        dst = target.split(".")[1]
        dst_layer = layer(target)

        if dst_layer == "repository" and own_layer == "router":
            yield line, "R2", f"router imports {target}, go through the service"
        elif (
            dst_layer == "repository"
            and owner in features
            and dst != owner
            and (owner, target, name) not in REPOSITORY_EXCEPTIONS
        ):
            symbol = f"{target}.{name}" if name else target
            yield line, "R1", f"{owner} reaches into {symbol}, call {dst}'s service"

        if (
            owner in SHARED
            and dst in features
            and rel != MODEL_REGISTRY
            and (rel, target) not in SHARED_EXCEPTIONS
        ):
            yield line, "R5", f"{owner}/ imports {dst}, shared code sits under it"

        if dst == "assistant" and owner not in ("assistant", None):
            yield line, "R7", f"{owner} imports assistant, the dependency goes one way"
        if owner == "inventory" and dst == "orders" and rel != RESERVATION_MODEL:
            yield line, "R7", "inventory imports orders, orders calls inventory instead"

        if (
            dst == "worker"
            and owner in features - {"worker"}
            and not rel.endswith("/dependencies.py")
        ):
            yield line, "R8", "inject the worker task from dependencies.py"


def check_file(path: Path, features: set[str]) -> Iterator[tuple[int, str, str]]:
    rel = path.relative_to(ROOT).as_posix()
    module = rel.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
    parts = module.split(".")
    owner = parts[1] if len(path.relative_to(APP).parts) > 1 else None
    own_layer = layer(module)
    try:
        tree = ast.parse(path.read_text(), filename=rel)
    except SyntaxError as error:
        yield error.lineno or 1, "SYNTAX", "cannot parse, no rule was checked here"
        return

    found = imports(tree, module, path.name == "__init__.py")
    yield from check_imports(rel, owner, own_layer, features, found)

    if own_layer == "repository" and rel not in COMMITTING_REPOSITORIES:
        for call in method_calls(tree, "commit"):
            yield (
                call.lineno,
                "R3",
                "repository commits, flush() and let the caller commit",
            )

    if rel == INVENTORY_SERVICE:
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef) and node.name.endswith(
                "_for_item"
            ):
                for call in method_calls(node, "commit"):
                    yield call.lineno, "R9", f"{node.name} commits, the order does that"

    for node in ast.walk(tree):
        # simple statements only, so each query is judged on its own
        if not isinstance(node, (ast.Assign, ast.AnnAssign, ast.Return, ast.Expr)):
            continue
        for call in method_calls(node, "with_for_update"):
            if not populates_existing(node):
                yield (
                    call.lineno,
                    "R10",
                    "FOR UPDATE without execution_options(populate_existing=True)",
                )


def main() -> int:
    features = {
        p.name
        for p in APP.iterdir()
        if (p / "__init__.py").is_file() and p.name not in SHARED
    }
    violations = [
        f"{path.relative_to(ROOT).as_posix()}:{line} [{rule}] {message}"
        for path in sorted(APP.rglob("*.py"))
        for line, rule, message in check_file(path, features)
    ]
    for violation in violations:
        print(violation)
    if violations:
        print(f"{len(violations)} architecture violation(s)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
