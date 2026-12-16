# altium_mcp

Офлайн-инструменты для чтения, проверки и редактирования файлов Altium
(`.PrjPcb`, `.SchDoc`, `.PcbDoc`) без запущенного Altium.

> **Текущий статус: CLI-заготовка.** Это ещё не полноценный MCP-сервер.
> Сейчас проект предоставляет набор команд `altium-bridge`, которые читают
> файлы на диске и печатают JSON. Команды спроектированы так, чтобы позже
> стать инструментами MCP-сервера. Подробное описание всех команд —
> в [docs/TOOLS.md](docs/TOOLS.md).

Проект построен на вендоренной копии
[altium_monkey](https://github.com/wavenumber-eng/altium_monkey).

## Что уже работает

- Чтение проекта, схемы и печатной платы без Altium.
- Netlist, BOM, компоненты, классы цепей, правила проектирования и заметки.
- Проверки номиналов, напряжений, неподключённых выводов и зазоров.
- Метаданные цепей: напряжение, provenance, домен, источник/нагрузки.
- Проверки доменов SOM, `VCCIO`-select, DNP-обратного питания, island-цепей
  и соответствия имени цепи функции пина по pin definition.
- Варианты монтажа Altium: `variants` и `--variant` (DNP/Not Fitted
  применяются из `[ProjectVariantN]` в `.PrjPcb`).
- Пользовательские правила в текстовом файле (`assert`).
- Семантический diff двух netlist-ов.
- Добавление дорожек, переходных отверстий и регионов из JSON.
- Рендер схемы или платы в SVG для визуальной проверки.

## Требования

- **Python 3.12–3.14** (требование `altium_monkey`).
- **Linux, macOS или WSL2** — `setup.sh` написан под Bash.
- Доступ в интернет при первой установке: зависимости ставятся через `pip`.
- Altium Designer **не нужен** — файлы читаются напрямую с диска.

На Windows рекомендуется WSL2. Нативный Git Bash может не подойти из-за
двоичных зависимостей (`freetype-py`, `uharfbuzz` и др.).

## Установка

```bash
git clone https://github.com/ig0r54/altium_mcp.git
cd altium_mcp
./setup.sh
```

`setup.sh` делает следующее:

1. Создаёт `.venv`, если его ещё нет.
2. Ставит зависимости `altium-monkey[examples]`.
3. Удаляет pip-версию `altium-monkey` — используется вендоренная копия.
4. Прописывает в venv пути к `vendor/altium_monkey/src/py` и `src/`.
5. Проверяет импорт `altium_monkey`.

После установки доступен запуск:

```bash
./altium-bridge --help
```

## Быстрая проверка

Укажите путь к любому проекту Altium:

```bash
export PRJ=/path/to/project.PrjPcb
./altium-bridge probe "$PRJ"
```

Успешный ответ — JSON с `"ok": true`, числом листов, компонентов и путями
к `PcbDoc`.

Если проекта под рукой нет, проверьте справку:

```bash
./altium-bridge --help
./altium-bridge netlist --help
```

## Примеры использования

```bash
# Сводка по проекту
./altium-bridge probe "$PRJ"

# Netlist в JSON и компактном текстовом виде
./altium-bridge netlist "$PRJ"
./altium-bridge netlist "$PRJ" --format text

# Цепь +5 В и компонент R9
./altium-bridge netlist "$PRJ" --net +5
./altium-bridge netlist "$PRJ" --designator R9

# Компоненты схемы и BOM
./altium-bridge read-sch "$PRJ"
./altium-bridge read-sch "$PRJ" --designator U1 --pins

# Плата: компоненты, дорожки, переходные отверстия, регионы
./altium-bridge read-pcb --prj "$PRJ"

# Классы цепей и правила проекта
./altium-bridge classes --prj "$PRJ"
./altium-bridge rules --prj "$PRJ" --kind Clearance

# Проверки проекта
./altium-bridge check "$PRJ"
./altium-bridge check "$PRJ" --only voltage,nominals
./altium-bridge check "$PRJ" --assert examples/combi-bioler.asserts

# Варианты монтажа: какой вариант текущий и что в нём Not Fitted
./altium-bridge variants "$PRJ"
./altium-bridge netlist "$PRJ" --variant default --designator R190

# Напряжения/домены в netlist + внешняя карта рельсов и pinout SOM
./altium-bridge pinout import som-pin.csv -o som-pinout.json
./altium-bridge netlist "$PRJ" --with-voltages --with-domains \
  --rail-map examples/review-config.example.json
./altium-bridge check "$PRJ" --rail-map examples/review-config.example.json \
  --only rail_islands,voltage_domains,vccio_select,dnp_backfeed,connector_identity,pin_function
./altium-bridge check "$PRJ" --rail-map examples/review-config.example.json --format md

# Проверка зазоров
./altium-bridge check-clearance --prj "$PRJ"

# Рендер в SVG
./altium-bridge render --kind pcb --prj "$PRJ" -o board.svg
./altium-bridge render --kind sch --prj "$PRJ" -o schematic.svg

# Добавление геометрии из JSON
./altium-bridge edit-pcb --prj "$PRJ" \
  --route examples/route-sample.json \
  -o routed.PcbDoc
```

## Настройка

Отдельного конфигурационного файла нет. Всё задаётся аргументами команд:

- путь к проекту — `.PrjPcb`;
- путь к плате — `.PcbDoc`, если нужно читать плату без проекта;
- фильтры (`--net`, `--designator`, `--kind`, `--only`);
- выходные пути (`-o`, `--output`).

Лаунчер `./altium-bridge` можно вызывать из любого каталога. Для запуска
из Python используйте `.venv/bin/python -m altium_bridge`.

Обновление после `git pull`:

```bash
./setup.sh
```

Если окружение сломалось, пересоздайте его:

```bash
rm -rf .venv
./setup.sh
```

### Интеграция с LLM и MCP

Сейчас `altium-bridge` — обычная CLI-программа. Она не слушает порт и не
говорит на протоколе MCP. Интеграция возможна так:

- LLM/агент запускает `./altium-bridge ...` как shell-команду;
- результат читается как JSON (`ok`, данные, ошибки);
- код возврата `0` — успех, `1` — ошибка или найденные error-находки.

В будущем те же операции планируется обернуть в MCP-сервер (stdio), где
каждая команда станет отдельным tool. Пока такого сервера в репозитории нет.

## Структура проекта

```text
src/altium_bridge/          # CLI-слой и логика проверок/рендера
vendor/altium_monkey/       # вендоренная копия upstream-библиотеки
examples/                   # примеры route-спеки и assert-файла
docs/TOOLS.md               # описание всех инструментов
docs/ROUTER-NOTES.md        # заметки по будущему автотрассировщику
docs/TEXT-REPRESENTATION.md # текстовый netlist и semantic diff
setup.sh                    # установка окружения
altium-bridge               # лаунчер CLI
```

Каталоги `.venv/`, `references/` и `work/` являются локальными и не входят
в репозиторий.

## Ограничения

- Офлайн-слой **не выполняет заливку меди** (polygon pour) и **не запускает
  DRC/ERC Altium**. Для этого нужен живой Altium.
- `check-clearance` — приближённая геометрическая проверка по правилам платы,
  а не замена DRC Altium.
- `edit-pcb` добавляет дорожки, vias и регионы, но не перестраивает
  существующую трассировку и не делает autorouting.
- Формат `.PcbDoc`/`.SchDoc` сложный; часть объектов может читаться неполно.
  Для диагностики используйте `probe`, `read-pcb` и `render`.

## Документация

- [docs/TOOLS.md](docs/TOOLS.md) — все команды, аргументы и поля JSON.
- [docs/ROUTER-NOTES.md](docs/ROUTER-NOTES.md) — требования к будущему
  автотрассировщику.
- [docs/TEXT-REPRESENTATION.md](docs/TEXT-REPRESENTATION.md) — зачем нужен
  текстовый netlist и как работает семантический diff.
- [rules.md](rules.md) — постоянные критерии проверки электрических схем.

## Лицензия

`altium_monkey` распространяется под **AGPL-3.0-or-later**. Вендоренная копия
находится в `vendor/altium_monkey/` вместе с текстом лицензии; полный текст
также лежит в корневом файле [LICENSE](LICENSE). Учитывайте требования AGPL
при публикации и сетевом использовании производных версий.
