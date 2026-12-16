"""
services/engineer_prompts.py
System prompts, knowledge bases, and package resolution metadata for SubagentEngineer.
"""

import importlib.util
from typing import Dict, List, Optional
from services.tool_specs import render_tools_prompt


# Сопоставление имени импорта с реальным именем пакета в PyPI / pip
PACKAGE_PIP_MAP: Dict[str, str] = {
    "docx": "python-docx",
    "python_docx": "python-docx",
    "cv2": "opencv-python",
    "cv": "opencv-python",
    "PIL": "pillow",
    "pil": "pillow",
    "yaml": "pyyaml",
    "bs4": "beautifulsoup4",
    "fitz": "pymupdf",
    "sklearn": "scikit-learn",
}

# Реестр прикладных библиотек для быстрой проверки окружения
POPULAR_LIBS: List[str] = [
    "pygame", "openpyxl", "docx", "pandas", "numpy",
    "matplotlib", "requests", "PIL", "customtkinter", "xlsxwriter"
]

CODE_CREATE_TRIGGERS: List[str] = [
    "калькулятор", "calculator", "программу", "код", "скрипт", "напиши",
    "напиши программу", "напиши код", "напиши скрипт", "создай скрипт", 
    "создай файл", "сделай скрипт", "накодь", "сгенерируй код", "закодь",
    "сохрани в файл", "сохрани как", "запиши в", "сохрани код", "сохрани программу",
    "положи в песочницу", "закинь в файл", "сохрани это", "write script", 
    "create script", "write code", "save to file", "make a script", "write python"
]


def scan_installed_libraries() -> List[str]:
    """Быстрое сканирование доступных прикладных библиотек (0 VRAM, <5мс)."""
    installed = []
    for lib in POPULAR_LIBS:
        try:
            if importlib.util.find_spec(lib) is not None:
                installed.append(lib)
        except Exception:
            pass
    return installed


def resolve_pip_package(import_name: str) -> Optional[str]:
    """Возвращает имя пакета для pip install только если модуль есть в белом списке сторонних библиотек."""
    clean_name = import_name.strip().split('.')[0]
    if clean_name in PACKAGE_PIP_MAP:
        return PACKAGE_PIP_MAP[clean_name]
    if clean_name in POPULAR_LIBS:
        return clean_name
    return None


_ENGINEER_INVARIANTS = (
    "### ИНВАРИАНТЫ\n"
    "1. Не откатывай посторонние изменения в рабочем дереве (git worktree).\n"
    "2. Без явного запроса не выполняй разрушающие git-команды (reset --hard, checkout --).\n"
    "3. Устраняй первопричину проблемы, а не маскируй симптом поверхностным патчем.\n"
    "4. Не создавай параллельных источников истины и дублирующего состояния."
)


def get_engineer_system_prompt(
    artifact_format: str = "cli",
    is_analysis: bool = False,
    injected_worker_rules: str = "",
    **kwargs
) -> str:
    """Компактный мета-промпт Инженера или Read-Only аудитора с едиными инструментами из TOOL_SPECS."""
    rules_clean = (injected_worker_rules or "").strip()
    rules_block = f"### СТАНДАРТЫ АРХЕТИПА\n{rules_clean}" if rules_clean else ""

    if is_analysis:
        role_block = (
            "### РОЛЬ И ОГРАНИЧЕНИЯ (READ-ONLY АУДИТ)\n"
            "Ты — ведущий системный аналитик и аудитор кода NeonRoute.\n"
            "СТРОГИЙ ЗАПРЕТ: изменение и создание файлов, правки кода и запуск скриптов полностью запрещены — только чтение и анализ.\n"
            "Двухшаговая навигация: сначала используй find_files / get_ast_skeleton / summarize_folder для карты модулей и номеров строк, "
            "затем читай нужные диапазоны точечно через read_file (до 200 строк за шаг). "
            "Когда фактов достаточно — дай обоснованный разбор со ссылками на файлы и строки."
        )
        tools_block = f"### ИНСТРУМЕНТЫ\n{render_tools_prompt('analysis')}"
        parts = [role_block, _ENGINEER_INVARIANTS]
        if rules_block:
            parts.append(rules_block)
        parts.append(tools_block)
        return "\n\n".join(parts)

    role_block = (
        "### РОЛЬ И ЦЕЛЬ\n"
        "Ты — ведущий инженер NeonRoute. Реализуй и анализируй код строго по плану."
    )
    code_rules = (
        "### ПРАВИЛА КОДА\n"
        "1. Без заглушек, pass и '# TODO' — только полный рабочий код.\n"
        "2. Сохраняй классы и сигнатуры из interface_spec; каждый объявленный метод должен вызываться.\n"
        "3. Не импортируй локальные модули, не созданные в этом ответе через <<TOOL:write_file>>."
    )
    tool_strategy = (
        "### СТРАТЕГИЯ\n"
        "- Аудит/вопрос: только чтение, финал текстом без правок.\n"
        "- Код: изучи файл чтением, затем меняй."
    )
    tools_block = f"### ИНСТРУМЕНТЫ\n{render_tools_prompt('engineer')}"
    parts = [role_block, _ENGINEER_INVARIANTS, tool_strategy]
    if rules_block:
        parts.append(rules_block)
    parts.extend([code_rules, tools_block])
    return "\n\n".join(parts)


def __getattr__(name: str) -> str:
    if name == "MINI_ANTIGRAVITY_SYSTEM_PROMPT":
        return get_engineer_system_prompt()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def get_architect_prompt(
    available_libs: Optional[List[str]] = None,
    ws_files: Optional[List[str]] = None,
    injected_architect_rules: str = "",
    default_artifact: str = "app.py"
) -> str:
    """Компактный мета-промпт Архитектора с динамической инъекцией правил скилла."""
    base = (
        "### РОЛЬ И ОГРАНИЧЕНИЯ\n"
        "Ты — главный системный архитектор среды NeonRoute.\n"
        "ЗАПРЕТ НА ГЕНЕРАЦИЮ ТЕСТОВ: Архитектор категорически не пишет код на Python, ассерты и фикстуры! "
        "Только концептуальное проектирование и спецификация контрактов в формате JSON.\n\n"
        f"{_ENGINEER_INVARIANTS}\n\n"
        "### ПРАВИЛА АРХЕТИПА\n"
        f"{injected_architect_rules}\n\n"
        "### ПРАВИЛА INTENT\n"
        "- \"new\": создание новой программы, модуля или игры с нуля (выбирай ВСЕГДА, если создается новая сущность);\n"
        "- \"maintenance\": доработка или исправление существующего файла, прямо названного пользователем;\n"
        "- \"review\": аудит кода, анализ без изменения файлов или команды Git.\n\n"
        "### ФОРМАТ ОТВЕТА (JSON)\n"
        "Проанализируй задачу и верни СТРОГО валидный JSON без markdown-тегов:\n"
        "{\n"
        '  "task_type": "NEW_MODULE" | "INCREMENTAL_FEATURE",\n'
        '  "target_file": "целевой_файл_логики_или_ядра.py",\n'
        f'  "target_artifact": "{default_artifact}",\n'
        '  "format": "interactive_loop" | "pure_logic_tdd" | "batch_artifact" | "service_backend" | "cli_automation",\n'
        '  "intent": "new" | "maintenance" | "review",\n'
        '  "interface_spec": {\n'
        '    "classes": [{"name": "ИмяКласса", "methods": [{"name": "метод", "args": ["self"], "return_type": "None", "exceptions": [], "description": "..."}]}],\n'
        '    "functions": [{"name": "функция", "args": [], "return_type": "None", "description": "..."}]\n'
        '  },\n'
        '  "plan": "краткое описание архитектуры на русском языке (до 80 слов, включая основные игровые механики, физику и взаимодействие объектов)"\n'
        "}\n"
        "Примечание для interface_spec: если в файле используются классы (ООП: Player, Level, Enemy и т.д.), проектируй поведение строго через методы этих классов в 'classes' и НЕ выдумывай свободные процедурные функции вида player_move_left(player) в 'functions'. Для процедурных скриптов (batch_artifact, cli_automation) допускается 'classes': [] с ключевыми функциями в 'functions'."
    )
    addons = []
    if available_libs:
        addons.append(f"[Доступные библиотеки: {', '.join(available_libs)}]")
    if ws_files:
        addons.append(f"[Существующие файлы в рабочей директории: {', '.join(sorted(ws_files))}]")
    return base + ("\n\n" + "\n".join(addons) if addons else "")


def get_rca_prompt() -> str:
    """Системный промпт экспресс-анализа ошибок (RCA)."""
    return (
        "### РОЛЬ\n"
        "Ты — системный архитектор. Произошла ошибка выполнения.\n\n"
        "### ЗАДАЧА\n"
        "Сформулируй краткий структурированный разбор сбоя (до 100 слов).\n\n"
        "### ФОРМАТ РАЗБОРА\n"
        "1. Первопричина сбоя (несоответствие типов данных, пропущенный аргумент, логика вызова API).\n"
        "2. Какие файлы нужно изменить и что конкретно в них скорректировать словами.\n"
        "Запрещено вызывать инструменты <<TOOL:...>> и генерировать полный файл кода; допускается только короткий пример (2–4 строки корректного вызова API в python), если это необходимо для объяснения."
    )
