"""Подсчёт операторов внутри функций основных прикладных сервисов."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = ("tickets", "classifier", "assignment", "kb", "text", "reporting")
DECLARATIONS = (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def count_operators(source):
    tree = ast.parse(source)
    count = 0
    # Только тела функций. Константы модуля и объявления полей классов исключены.
    for function in tree.body:
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for statement in ast.walk(function):
            if not isinstance(statement, ast.stmt) or isinstance(statement, DECLARATIONS):
                continue
            if (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant)
                    and isinstance(statement.value.value, str)):
                continue
            count += 1
    return count


if __name__ == "__main__":
    total = 0
    for name in MODULES:
        path = ROOT / "helpdesk" / "services" / f"{name}.py"
        count = count_operators(path.read_text(encoding="utf-8"))
        total += count
        print(f"{path.relative_to(ROOT)}: {count}")
    print(f"Итого: {total}")
