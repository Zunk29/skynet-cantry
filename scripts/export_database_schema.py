"""Export the column dictionary, PostgreSQL DDL and analysis JSON schema."""

import json
from pathlib import Path

from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from skynet_llm.db import Base
from skynet_llm.presentation import TxtAnalysis
from skynet_llm.signal.sql_repository import SignalState  # noqa: F401 - register runtime table


def main():
    root = Path(__file__).resolve().parents[1]
    lines = [
        "# Строгое описание БД SkyNet: SQLAlchemy / PostgreSQL",
        "",
        "Источник схемы — `src/skynet_llm/db.py` и `src/skynet_llm/signal/sql_repository.py`. Одна БД, восемь бизнес-таблиц и служебная `signal_state`. Документ сформирован из ORM, включая комментарии каждого столбца. Перегенерация: `python scripts/export_database_schema.py`.",
        "",
        "[Правила записи и вложенные JSON-значения](database-integration.md) · [SQL-схема](../database/schema.sql) · [JSON Schema отчёта](../database/analysis.schema.json)",
        "",
        "NULL означает неизвестное/отсутствующее значение, а не ноль. Внешние ключи без каскадного удаления. Время — TIMESTAMP WITH TIME ZONE, ввод только aware datetime, нормализация в UTC. Календарные периоды определяются в Europe/Moscow.",
        "",
        "Схема создаёт новые таблицы, не мигрирует старый SQL-прототип. PostgreSQL CHECK на JSONB проверяет контейнер; связи внутри JSON и цитаты проверяет адаптер. Изменять JSON минуя валидатор нельзя.",
        "",
    ]
    sql = []
    for table in Base.metadata.sorted_tables:
        lines += [
            f"## {table.name}",
            "",
            "| Столбец | Тип PostgreSQL | NULL | По умолчанию | Ключ | Назначение и допустимые значения |",
            "|---|---|---|---|---|---|",
        ]
        for column in table.columns:
            assert column.comment, f"Missing description: {table.name}.{column.name}"
            keys = ["PK"] if column.primary_key else []
            keys += ["FK " + key.target_fullname for key in column.foreign_keys]
            default = (
                str(column.server_default.arg)
                if column.server_default
                else str(column.default.arg)
                if column.default
                else "генерируется БД"
                if column.primary_key and len(table.primary_key.columns) == 1
                else "нет"
            )
            lines.append(
                "| "
                + " | ".join(
                    [
                        column.name,
                        str(column.type.compile(dialect=postgresql.dialect())),
                        "да" if column.nullable else "нет",
                        default,
                        ", ".join(keys),
                        column.comment.replace("|", "\\|"),
                    ]
                )
                + " |"
            )
        lines += ["", "Ограничения:"]
        for constraint in sorted(table.constraints, key=lambda item: str(item.name)):
            if hasattr(constraint, "sqltext"):
                lines.append(f"- CHECK `{constraint.sqltext}`")
            elif constraint.__class__.__name__ == "UniqueConstraint":
                lines.append(
                    "- UNIQUE (`" + ", ".join(c.name for c in constraint.columns) + "`)"
                )
        for index in sorted(table.indexes, key=lambda item: item.name):
            statement = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
            lines.append("- Индекс: `" + statement + "`")
        lines.append("")
        sql.append(str(CreateTable(table).compile(dialect=postgresql.dialect())) + ";")
        sql.extend(
            str(CreateIndex(index).compile(dialect=postgresql.dialect())) + ";"
            for index in sorted(table.indexes, key=lambda item: item.name)
        )
    (root / "docs/database.md").write_text("\n".join(lines), encoding="utf-8")
    target = root / "database"
    target.mkdir(exist_ok=True)
    statements = "BEGIN;\n" + "\n".join(sql) + "\nCOMMIT;\n"
    (target / "schema.sql").write_text(
        "\n".join(line.rstrip() for line in statements.splitlines()) + "\n",
        encoding="utf-8",
    )
    (target / "analysis.schema.json").write_text(
        json.dumps(TxtAnalysis.model_json_schema(), ensure_ascii=False, indent=2)
        + "\n",
        encoding="utf-8",
    )
    print(
        f"Exported {len(Base.metadata.tables)} tables, column dictionary and JSON schema."
    )


if __name__ == "__main__":
    main()
