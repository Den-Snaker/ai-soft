#!/usr/bin/env python3
"""
Mission Helper — Коуч по ценностям, миссии и видению жизни.
Использует методики Ицхака Адизеса, Кайдзен/Икигай и Маргулана Сейсембаева.
"""

import os
import sys
import anthropic
from rich.console import Console
from rich.panel import Panel
from rich.text import Text
from rich.rule import Rule
from rich.prompt import Prompt
from rich.table import Table
from rich.columns import Columns

from prompts import METHODOLOGY_PROMPTS, METHODOLOGY_NAMES, WELCOME_MESSAGE
from values_db import VALUES_CATEGORIES, TOTAL_VALUES

console = Console()

MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")
MAX_TOKENS = 4096


class IncompleteReplyError(Exception):
    """The provider stopped without a complete assistant turn."""



def clear_screen():
    os.system("cls" if os.name == "nt" else "clear")


def print_welcome():
    clear_screen()
    console.print(Panel(
        Text(WELCOME_MESSAGE.strip(), justify="left"),
        border_style="bright_blue",
        padding=(1, 2),
    ))


def choose_methodology() -> str:
    """Выбор методики пользователем."""
    while True:
        choice = console.input("\n[bold cyan]Ваш выбор[/bold cyan] → ").strip()
        if choice == "1":
            return "adizes"
        elif choice == "2":
            return "kaizen"
        elif choice == "3":
            return "seisembayev"
        else:
            console.print("[red]Пожалуйста, введите 1, 2 или 3[/red]")


def print_header(methodology: str):
    """Шапка сессии."""
    name = METHODOLOGY_NAMES[methodology]
    console.print(Rule(f"[bold bright_blue]{name}[/bold bright_blue]"))
    console.print()


def print_commands_hint():
    """Подсказка по командам."""
    console.print(Panel(
        "[dim]Команды: [bold]/выход[/bold]  [bold]/итог[/bold]  "
        "[bold]/ценности[/bold]  [bold]/поиск <слово>[/bold]  "
        "[bold]/новый[/bold]  [bold]/помощь[/bold][/dim]",
        border_style="dim",
        padding=(0, 1),
    ))
    console.print()


def stream_response(client: anthropic.Anthropic, messages: list, system: str) -> str:
    """Отправляет запрос и стримит ответ. Возвращает полный текст."""
    console.print()
    console.print("[bold bright_blue]🧠 Коуч:[/bold bright_blue]")
    console.print()

    full_response = ""

    with client.messages.stream(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        system=system,
        messages=messages,
        **({"thinking": {"type": "adaptive"}}
           if os.environ.get("ANTHROPIC_THINKING", "adaptive") == "adaptive" else {}),
    ) as stream:
        in_thinking = False
        for event in stream:
            if event.type == "content_block_start":
                if event.content_block.type == "thinking":
                    in_thinking = True
                elif event.content_block.type == "text":
                    in_thinking = False

            elif event.type == "content_block_delta":
                if event.delta.type == "text_delta" and not in_thinking:
                    text = event.delta.text
                    full_response += text
                    console.print(text, end="", markup=False)

            elif event.type == "content_block_stop":
                in_thinking = False

        if stream.get_final_message().stop_reason != "end_turn":
            raise IncompleteReplyError("Incomplete model reply")

    console.print()
    console.print()
    return full_response


def get_summary_prompt() -> str:
    """Формирует запрос на итоговое резюме."""
    return """Пожалуйста, подведи итог нашей сессии.

Составь структурированное резюме в формате:

## 🎯 Выявленные ценности
(перечисли 5-7 ключевых ценностей человека, которые прозвучали в разговоре,
используй глагольные существительные — как в базе ценностей)

## 🌟 Миссия
(сформулируй миссию одним ёмким предложением на основе всего сказанного)

## 🔭 Видение
(опиши образ желаемого будущего — 3-5 предложений)

## 🗺️ Стратегические направления
(3-5 ключевых направлений для движения вперёд)

## ✅ Первые шаги
(3-5 конкретных действий на ближайшие 30 дней)

## 🚦 Фильтр решений
(сформулируй 3-5 персональных правила вида "Я действую, когда... / Я не действую, когда..."
на основе выявленных ценностей — чтобы пользователь мог применять их в жизни)

Будь конкретным — используй слова и формулировки самого человека из нашего разговора."""


# ─── КОМАНДЫ РАБОТЫ С БАЗОЙ ЦЕННОСТЕЙ ─────────────────────────────────────

def show_values_browser():
    """Просмотр базы ценностей по категориям."""
    clear_screen()
    console.print(Rule(f"[bold bright_blue]📚 БАЗА ЦЕННОСТЕЙ — {TOTAL_VALUES} ценностей[/bold bright_blue]"))
    console.print()

    # Показываем список категорий
    console.print("[bold]Категории:[/bold]")
    cats = list(VALUES_CATEGORIES.keys())
    for i, cat in enumerate(cats, 1):
        count = len(VALUES_CATEGORIES[cat])
        console.print(f"  [cyan]{i:>2}.[/cyan] {cat} [dim]({count})[/dim]")

    console.print()
    console.print("[dim]Введите номер категории, /поиск <слово>, или Enter для выхода:[/dim]")

    while True:
        choice = console.input("[bold cyan]→[/bold cyan] ").strip()

        if not choice:
            break

        if choice.startswith("/поиск ") or choice.startswith("/search "):
            query = choice.split(" ", 1)[1].strip()
            show_values_search(query)
            break

        try:
            idx = int(choice) - 1
            if 0 <= idx < len(cats):
                show_values_category(cats[idx])
            else:
                console.print("[red]Неверный номер[/red]")
        except ValueError:
            console.print("[red]Введите номер или /поиск <слово>[/red]")


def show_values_category(category: str):
    """Показывает все ценности выбранной категории."""
    clear_screen()
    values = VALUES_CATEGORIES[category]
    console.print(Rule(f"[bold bright_blue]{category}[/bold bright_blue]"))
    console.print()

    for name, desc, act, dont_act in values:
        console.print(Panel(
            f"[italic dim]{desc}[/italic dim]\n\n"
            f"[bold green]✓ Действую:[/bold green] {act}\n"
            f"[bold red]✗ Не действую:[/bold red] {dont_act}",
            title=f"[bold white]{name.upper()}[/bold white]",
            border_style="bright_blue",
            padding=(0, 1),
        ))

    console.print()
    console.input("[dim]Нажмите Enter для продолжения...[/dim]")


def show_values_search(query: str):
    """Полнотекстовый поиск по базе ценностей."""
    query_lower = query.lower()
    results = []

    for category, values in VALUES_CATEGORIES.items():
        for name, desc, act, dont_act in values:
            # Поиск в названии, описании и правилах
            searchable = f"{name} {desc} {act} {dont_act}".lower()
            if query_lower in searchable:
                results.append((category, name, desc, act, dont_act))

    if not results:
        console.print(f"\n[yellow]По запросу «{query}» ничего не найдено.[/yellow]")
        console.print("[dim]Попробуйте другое слово: создание, помощь, свобода, рост...[/dim]")
        return

    clear_screen()
    console.print(Rule(
        f"[bold bright_blue]🔍 Поиск «{query}» — найдено: {len(results)}[/bold bright_blue]"
    ))
    console.print()

    for category, name, desc, act, dont_act in results:
        console.print(Panel(
            f"[dim]{category}[/dim]\n\n"
            f"[italic dim]{desc}[/italic dim]\n\n"
            f"[bold green]✓ Действую:[/bold green] {act}\n"
            f"[bold red]✗ Не действую:[/bold red] {dont_act}",
            title=f"[bold white]{name.upper()}[/bold white]",
            border_style="bright_blue",
            padding=(0, 1),
        ))

    console.print()
    console.input("[dim]Нажмите Enter для продолжения...[/dim]")


def show_random_values(n: int = 5):
    """Показывает N случайных ценностей для вдохновения."""
    import random
    all_values = []
    for category, values in VALUES_CATEGORIES.items():
        for v in values:
            all_values.append((category, *v))

    sample = random.sample(all_values, min(n, len(all_values)))
    console.print()
    console.print(Rule("[bold]🎲 Случайные ценности для размышления[/bold]"))
    console.print()

    for category, name, desc, act, dont_act in sample:
        console.print(
            f"[bold cyan]{name}[/bold cyan] [dim]({category})[/dim]\n"
            f"  {desc}\n"
            f"  [green]✓[/green] {act}\n"
            f"  [red]✗[/red] {dont_act}\n"
        )


def values_for_session_context() -> str:
    """Возвращает компактное представление базы для системного промпта."""
    lines = [
        f"\n\n{'='*60}",
        f"БАЗА ЦЕННОСТЕЙ ({TOTAL_VALUES} ценностей)",
        "Используй эти ценности как подсказки и зеркало для пользователя.",
        "Когда он называет что-то важное — найди близкую ценность из базы",
        "и помоги уточнить через формулу: Действую / Не действую.",
        "="*60,
    ]
    for category, values in VALUES_CATEGORIES.items():
        lines.append(f"\n{category}")
        for name, desc, act, dont_act in values:
            lines.append(f"  • {name}: {desc}")
            lines.append(f"    ✓ {act}")
            lines.append(f"    ✗ {dont_act}")
    return "\n".join(lines)


# ─── ОСНОВНОЙ ЧАТ ──────────────────────────────────────────────────────────

def send_turn(client, messages: list, system: str, user_text: str) -> bool:
    """Commit one complete pair; transient API failures never poison history."""
    candidate = messages + [{"role": "user", "content": user_text}]
    try:
        response = stream_response(client, candidate, system)
    except IncompleteReplyError:
        console.print("[red]Ответ AI не завершён. История не изменена.[/red]")
        return False
    except anthropic.AuthenticationError:
        console.print("[red]Ошибка авторизации API. Проверьте конфигурацию.[/red]")
        return False
    except anthropic.RateLimitError:
        console.print("[red]Лимит API. Повторите вручную позже.[/red]")
        return False
    except anthropic.APIConnectionError:
        console.print("[red]Не удалось получить ответ от API. История не изменена.[/red]")
        return False
    except anthropic.APIError:
        console.print("[red]Ошибка AI API. История не изменена.[/red]")
        return False
    if not response.strip():
        console.print("[red]Получен пустой ответ. История не изменена.[/red]")
        return False
    messages[:] = candidate + [{"role": "assistant", "content": response}]
    return True


def run_chat_session(client: anthropic.Anthropic, methodology: str):
    """Основной цикл чата."""
    clear_screen()
    print_header(methodology)
    print_commands_hint()

    # Системный промпт = методика + база ценностей
    system_prompt = METHODOLOGY_PROMPTS[methodology] + values_for_session_context()
    messages = []

    # Первое сообщение от коуча — инициирует разговор
    if not send_turn(client, messages, system_prompt, "Начни сессию."):
        return

    while True:
        console.print()
        console.print(Rule(style="dim"))
        console.print()

        try:
            user_input = console.input("[bold green]Вы:[/bold green] ").strip()
        except (KeyboardInterrupt, EOFError):
            console.print("\n\n[dim]Сессия завершена.[/dim]")
            break

        if not user_input:
            continue

        cmd = user_input.lower().strip()

        # ── Выход
        if cmd in ("/выход", "/exit", "/quit", "выход"):
            console.print("\n[bold]До свидания! Продолжайте работу над собой. 🌟[/bold]")
            break

        # ── Итог сессии
        if cmd in ("/итог", "/summary", "/резюме"):
            if send_turn(client, messages, system_prompt, get_summary_prompt()):
                console.print(Panel(
                    "[bold]Резюме сформировано. Продолжайте или введите /выход[/bold]",
                    border_style="green",
                ))
            continue

        # ── Просмотр базы ценностей
        if cmd in ("/ценности", "/values", "/база"):
            show_values_browser()
            clear_screen()
            print_header(methodology)
            console.print("[dim]Вы вернулись в сессию. Продолжим...[/dim]\n")
            continue

        # ── Поиск по базе ценностей
        if cmd.startswith("/поиск ") or cmd.startswith("/search "):
            query = user_input.split(" ", 1)[1].strip()
            show_values_search(query)
            clear_screen()
            print_header(methodology)
            console.print("[dim]Вы вернулись в сессию. Продолжим...[/dim]\n")
            continue

        if cmd in ("/поиск", "/search"):
            console.print("[yellow]Укажите слово для поиска: /поиск свобода[/yellow]")
            continue

        # ── Случайные ценности
        if cmd in ("/случайные", "/random", "/рандом"):
            show_random_values(5)
            continue

        # ── Новая сессия
        if cmd in ("/новый", "/new", "/restart"):
            console.print("\n[bold]Начинаем новую сессию...[/bold]")
            fresh_messages = []
            if send_turn(client, fresh_messages, system_prompt, "Начни сессию."):
                messages[:] = fresh_messages
            continue

        # ── Помощь
        if cmd in ("/помощь", "/help", "/?"):
            console.print(Panel(
                "[bold]Доступные команды:[/bold]\n\n"
                "  [cyan]/итог[/cyan]             — резюме сессии: ценности, миссия, видение\n"
                "  [cyan]/ценности[/cyan]         — просмотр базы 216 ценностей по категориям\n"
                "  [cyan]/поиск[/cyan] [dim]<слово>[/dim]    — поиск ценностей по ключевому слову\n"
                "  [cyan]/случайные[/cyan]        — 5 случайных ценностей для вдохновения\n"
                "  [cyan]/новый[/cyan]            — начать новую сессию\n"
                "  [cyan]/выход[/cyan]            — завершить работу\n"
                "  [cyan]/помощь[/cyan]           — эта подсказка",
                title="Помощь",
                border_style="blue",
                padding=(0, 2),
            ))
            continue

        # ── Обычное сообщение: no speculative append before API success.
        send_turn(client, messages, system_prompt, user_input)


def main():
    # Проверка API ключа
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        console.print(Panel(
            "[bold red]Ошибка:[/bold red] Переменная окружения [bold]ANTHROPIC_API_KEY[/bold] не установлена.\n\n"
            "Установите её командой:\n"
            "[bold]export ANTHROPIC_API_KEY='ваш-ключ'[/bold]",
            border_style="red",
            title="Ошибка конфигурации",
        ))
        sys.exit(1)

    client = anthropic.Anthropic(api_key=api_key, timeout=30.0, max_retries=0)

    while True:
        print_welcome()
        try:
            methodology = choose_methodology()
        except (KeyboardInterrupt, EOFError):
            console.print("\n[dim]До свидания![/dim]")
            return

        console.print(f"\n[bold green]✓ Выбрана методика:[/bold green] {METHODOLOGY_NAMES[methodology]}")
        console.print("[dim]Нажмите Enter для начала сессии...[/dim]")

        try:
            input()
        except (KeyboardInterrupt, EOFError):
            console.print("\n[dim]До свидания![/dim]")
            sys.exit(0)

        run_chat_session(client, methodology)

        console.print()
        try:
            again = Prompt.ask(
                "[bold]Хотите выбрать другую методику?[/bold]",
                choices=["да", "нет", "д", "н", "yes", "no", "y", "n"],
                default="нет",
            )
            if again.lower() in ("нет", "н", "no", "n"):
                console.print("\n[bold]Спасибо за работу! Удачи на пути к себе. 🌟[/bold]\n")
                break
        except (KeyboardInterrupt, EOFError):
            console.print("\n[bold]До свидания![/bold]\n")
            break


if __name__ == "__main__":
    main()
