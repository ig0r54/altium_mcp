# План развития проверок схем (schema checkers)

Статус: часть проверок реализована (2026-12-17); ниже — фактический CLI.
Приоритет ниже, чем само ревью схем: сначала отчёт по проекту, потом автоматизация.
Основание: ручное ревью `tpk-mcu` выявило классы проверок, которые считаются скриптами и должны переехать в CLI.

## 1. Цель

Довести `altium-bridge` до состояния, когда типовой проход «питание + дифпары + разъёмы + уровни» выполняется одной командой с машиночитаемым отчётом (JSON + Markdown), а ручными остаются только выводы, требующие datasheet.

## 2. Что уже есть (внешние скрипты)

| Скрипт | Что делает | Куда переносить |
|---|---|---|
| `tools/diffcheck.py` | 112 дифпар, поиск swap `_P/_N` по номерам пинов | `check --diff-pairs` |
| `tools/spom_compare.py` | сверка netlist с PIN Definition xlsx по J1–J4 | `check --pinout <xlsx>` |
| `tools/q.py dangling` | цепи `terminal_count <= 1` | `check --dangling` |
| `tools/q.py rails` | список power rails из netlist | `check --rails` |
| `tools/domain_check.py` | карта «пин SOM → IO Power domain (CSV) → цепь → компонент» | `check --power-domains <csv>` |

## 3. Новые режимы `check`

### 3.1. `--diff-pairs`
- Вход: netlist.
- Логика: сгруппировать цепи по суффиксам `_P/_N`, `_DP/_DM`, `+/-`; для каждой пары собрать (designator, pin) на обоих концах; определить «порядок» пинов по pinout компонента (нужен словарь символов или эвристика по majority).
- Выход: список пар с `swap: true/false/unknown`; `unknown` — если у компонента нет pinout (разъёмы, диоды).
- Acceptance: на `tpk-mcu` находит 0 реальных swap и помечает 13 ложных как `unknown/false`.

### 3.2. `--pinout <xlsx>`
- Вход: netlist + xlsx (pin, alt functions, assigned function, voltage, direction).
- Логика: для каждого пина разъёма `J*` сопоставить имя цепи схемы с назначенной функцией; флаги:
  - `function_mismatch` — имя цепи не входит в список альтернативных функций;
  - `domain_mismatch` — цепь в другом домене (например, 3.3 В на VCCIO5);
  - `direction_mismatch` — `_RX` на выходе и т.п.
- Acceptance: `tpk-mcu` → `J1.34` (PERST на WAKEN), `J1.32` (CLKREQ на HDMI0_TX_ON), `CAN2_*` на `UART5_*`.

### 3.3. `--rails`
- Для каждой цепи из `power_rails`: найти источник (output-пин регулятора/SOM/разъёма) и нагрузки.
- Флаги: `no_source`, `no_load`, `near_duplicate_name` (нормализация имён).
- Acceptance: `tpk-mcu` → `3V3_XCO1` (`no_source`), `3V3_XCO_1` (`no_load`).

### 3.4. `--budget <yaml>`
- Вход: YAML с токами нагрузок (`designator`/`net` → `I_typ`, `I_max`) и лимитами источников.
- Выход: таблица «источник → Σ нагрузок → % → verdict».
- Acceptance: `DD1` 3 А → `over` при пике M.2 2.5 А.

### 3.5. `--dangling` и `--single-pin`
- Уже есть в `q.py`; добавить в `check` как отдельные findings с severity.

### 3.6. `--power-domains <csv>`
- Вход: netlist + CSV pin definition (`PIN; alt; Pad; Pull; Function; Default; IO Power domain; RK pin`).
- Логика: для каждого пина SOM взять `IO Power domain`; найти цепь и ближайший компонент/рельс; проверить:
  - `domain_mismatch` — высокий уровень домена выше `VDDIO`/абс. максимума приёмника;
  - `missing_shift` — домен 3.3 В приходит на 1.8-вход (или наоборот) без сдвига;
  - `select_default` — домен-переключатель (`VCCIO5`, `VCCIO_SD_S0`) и его дефолт при NC;
  - `dnp_backfeed` — на цепи выхода SOM есть DNP-резистор к более высокому рельсу.
- Реализация: `check --only voltage_domains,vccio_select,connector_identity,pin_function --pinout <csv|xlsx> --rail-map <json>`.
- Выход: findings JSON (или `--format md`); `status: verify` для мест, требующих datasheet/SOM manual.
- Acceptance: `tpk-mcu` → `J1.52/54` (VCCIO_SD_S0 selectable vs CAN 3.3 V), `J3.80` (VCCIO5_CTRL NC), `R190/R271` DNP.
- Важно: не сопоставлять разъёмы только по designator. Проверять `library_ref`, `pin_count`, `physical_sheet_id` (см. `rules.md`, CONN-06).

## 4. Общие требования

1. Не менять схему/PCB; только чтение.
2. Все проверки — идемпотентные, без сети.
3. Отчёт: `findings[]` c полями `rule_id` (из `rules.md`), `severity`, `sheet`, `designator`, `net`, `message`, `status` (`confirmed|verify`).
4. Кэш netlist читать с `encoding="utf-16"` (см. `rules.md`, §13).
5. Тесты: golden-набор на `tpk-mcu` (netlist + ожидаемые findings), чтобы фиксировать регрессии.

## 5. Порядок работ

1. `--dangling`, `--rails` (на базе `q.py`) — 0.5 дня.
2. `--diff-pairs` (перенос `diffcheck.py`) — 1 день.
3. `--pinout` (перенос `spom_compare.py`, словарь колонок) — 1–2 дня.
4. `--budget` — 1 день после того, как автор даст токи.
5. Markdown-рендер отчёта — 0.5 дня.

## 6. Открытые вопросы

- Где хранить pinout-словари для разных SOM (xlsx имеет разную структуру)?
- Нужен ли `--severity` фильтр и `--fail-on critical` для CI?
- Как помечать «assembly only» компоненты, чтобы не ловить `unconnected_component`?