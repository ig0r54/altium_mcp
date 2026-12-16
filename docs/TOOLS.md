# Инструменты altium-bridge

> **Статус:** это CLI-инструменты, а не MCP-сервер. Полноценная MCP-обёртка
> пока не реализована. Команды ниже — будущие MCP-tools.

Все инструменты запускаются через лаунчер:

```bash
./altium-bridge <tool> [аргументы]
```

Общие правила:

- Пути к файлам можно передавать абсолютные или относительные.
- Геометрия в ответах указывается в миллиметрах, если не сказано иное.
- Большинство команд печатает один JSON-документ в stdout.
- Успех: код возврата `0`. Ошибка: `1` и JSON с `"ok": false` либо
  `counts.error > 0` у проверок.
- Команды не изменяют исходные файлы, кроме `edit-pcb` и `render`
  (они пишут новый файл по указанному пути).

## Сводная таблица

| Инструмент | Назначение |
|---|---|
| `probe` | Загрузить проект и показать краткую сводку |
| `netlist` | Netlist схемы: цепи, выводы, значения |
| `read-sch` | Компоненты схемы и BOM |
| `read-pcb` | Компоненты и геометрия печатной платы |
| `classes` | Классы цепей/компонентов и differential pairs |
| `rules` | Правила проектирования платы в мм |
| `notes` | Свободный текст и заметки со схемы |
| `variants` | Список вариантов монтажа и DNP-обозначений |
| `check` | Встроенные проверки проекта, включая домены и rail islands |
| `pinout` | Импорт pin definition SOM/SoC (CSV/XLSX) в JSON |
| `assert` | Пользовательские правила из текстового файла |
| `check-clearance` | Проверка зазоров между медью |
| `edit-pcb` | Добавить дорожки, vias и регионы из JSON |
| `render` | Отрисовать схему или плату в SVG |
| `diff` | Семантический diff двух netlist-ов |

---

## probe

Проверяет, что проект читается, и возвращает краткую сводку.

```bash
./altium-bridge probe project.PrjPcb
```

Аргументы:

- `prj` — путь к `.PrjPcb`.

Ответ:

```json
{
  "ok": true,
  "project": "project.PrjPcb",
  "schema": "...",
  "sheets": ["..."],
  "component_count": 123,
  "pcbdoc_paths": ["board.PcbDoc"]
}
```

Используйте как первую команду при диагностике: если `probe` не работает,
остальные команды тоже не смогут загрузить проект.

---

## netlist

Строит netlist схемы. По умолчанию обогащает цепи данными о power-port,
net labels и supply-правилах.

```bash
./altium-bridge netlist project.PrjPcb
./altium-bridge netlist project.PrjPcb --net +5
./altium-bridge netlist project.PrjPcb --designator R9
./altium-bridge netlist project.PrjPcb --format text
```

Аргументы:

- `prj` — путь к `.PrjPcb`.
- `--net SUBSTRING` — фильтр цепей по подстроке имени.
- `--designator D` — только цепи, которые касаются компонента `D`.
- `--no-enrich` — не добавлять power-port/label/supply-аннотации.
- `--format json|text` — JSON (по умолчанию) или компактный текст.
- `--no-components` — не добавлять блок компонентов в текстовый формат.
- `--with-voltages` — добавить `nominal_v`, `min_v`, `max_v`,
  `voltage_basis`, `voltage_confidence`, `voltage_evidence`, `source[]`,
  `loads[]`, `net_flags[]`.
- `--with-domains` — добавить `domain` (`io_3v3`, `io_1v8`,
  `io_vccio_sd_s0`, `analog`, ...).
- `--rail-map FILE` / `--config FILE` — внешняя карта рельсов/доменов
  (JSON, TOML или YAML при установленном PyYAML).
- `--pinout FILE` — pin definition SOM (CSV/XLSX/JSON); переопределяет
  `som.pinout` из конфига.
- `--variant NAME` — применить вариант монтажа (по умолчанию текущий из
  `[Design] CurrentVariant`).

JSON-ответ содержит:

- `source`, `net_count`, `nets`, `sheets`;
- `cross_sheet_nets` — цепи, проходящие через несколько листов;
- `power_rails`, `ground_nets` — распознанные питания и земли;
- для каждой цепи: `name`, `auto_named`, `terminal_count`,
  `pins_by_designator`, `sheet_count`, `sheets`, `is_cross_sheet`,
  `terminals`, `power_port_styles`, `labels`, `is_power_rail`, `is_ground`,
  `supply_rule`, `has_net_label`;
- при `--with-voltages/--with-domains`: `nominal_v`, `min_v`, `max_v`,
  `voltage_basis`, `voltage_confidence`, `voltage_evidence`, `domain`,
  `source`, `loads`, `net_flags`;
- верхнеуровневый `rail_map[]` с provenance каждого силового рельса.

`voltage_basis` принимает значения `config`, `supply_rule`, `som_pinout`,
`som_mixed`, `rail_name`, `acdc_drain`, `unknown`. Если напряжение нельзя
доказать, `nominal_v` остаётся `null`, а `voltage_basis` — `unknown`.

`--format text` печатает компактный SKiDL-подобный документ: имя цепи и
список выводов `R9.1`, `C4.2` и т.п., а также `V=`, `vsrc=` и `domain=`.

---

## read-sch


Показывает компоненты схемы (BOM-подобное представление).

```bash
./altium-bridge read-sch project.PrjPcb
./altium-bridge read-sch project.PrjPcb --designator U1 --pins
```

Аргументы:

- `prj` — путь к `.PrjPcb`.
- `--designator D` — только один компонент.
- `--pins` — добавить выводы: имя, электрический тип, цепь, unit.
- `--variant NAME` — применить вариант монтажа при расчёте `dnp/fitted`.

Ответ:

- `sheet_count`, `component_count`, `components`;
- компонент: `designator`, `value`, `footprint`, `library_ref`,
  `description`, `layer`, `x_mm`, `y_mm`, `rotation`, `parameters`;
- `multi_part: true` и `units` — для многосекционных компонентов
  (например, сдвоенный диод `VD3A/VD3B`);
- при `--pins`: `pins[]` с `pin`, `name`, `electrical`, `net`, `unit`.

---

## read-pcb

Читает компоненты и геометрию платы.

```bash
./altium-bridge read-pcb --prj project.PrjPcb
./altium-bridge read-pcb --pcb board.PcbDoc --limit 5
./altium-bridge read-pcb --prj project.PrjPcb --no-geometry
```

Аргументы:

- `--prj` — путь к `.PrjPcb` (плата берётся из проекта).
- `--pcb` — путь к `.PcbDoc` напрямую; имеет приоритет над `--prj`.
- `--limit N` — ограничить число объектов в каждой категории.
- `--no-geometry` — не выводить дорожки, pads, vias и регионы.

Ответ:

- `source`, `units: "mm"`, `counts`;
- `components[]` — компоненты платы;
- `nets[]` — имена и индексы цепей;
- `tracks[]` — `start_mm`, `end_mm`, `width_mm`, `layer`, `net_name`,
  `is_keepout`, `is_polygon_outline`;
- `pads[]` — координаты, размеры, отверстие, слой, `net_name`, компонент;
- `vias[]` — координаты, диаметр, отверстие, слои, `net_name`;
- `regions[]` — контур, слой, `net_name`, тип, флаги keepout/cutout.

---

## classes

Показывает классы цепей/компонентов и differential pairs с платы и схемы.

```bash
./altium-bridge classes --prj project.PrjPcb
./altium-bridge classes --prj project.PrjPcb --source pcb
./altium-bridge classes --prj project.PrjPcb --source sch
./altium-bridge classes --prj project.PrjPcb --kind diff_pair --source pcb
```

Аргументы:

- `--prj` — путь к `.PrjPcb`.
- `--pcb` — путь к `.PcbDoc`.
- `--kind` — фильтр классов платы (`NET`, `COMPONENT`, `PAD`,
  `diff_pair` и т.п.).
- `--source auto|pcb|sch|both` — что показывать (по умолчанию `auto`).

Ответ:

- `pcb.classes[]` — `name`, `kind`, `enabled`, `member_count`, `members`;
- `pcb.differential_pairs[]` — `name`, `positive_net`, `negative_net`,
  `layer`;
- `schematic.component_classes[]`, `schematic.net_classes[]` — классы,
  заданные через Blanket/Parameter Set;
- `schematic.differential_pair_directives[]` — директивы diff-pair на схеме.

---

## rules

Показывает правила проектирования платы. Геометрия переводится в мм.

```bash
./altium-bridge rules --prj project.PrjPcb
./altium-bridge rules --prj project.PrjPcb --kind Clearance
./altium-bridge rules --prj project.PrjPcb --kind SupplyNets --all
```

Аргументы:

- `--prj` — путь к `.PrjPcb`.
- `--pcb` — путь к `.PcbDoc`.
- `--kind` — фильтр по типу правила (`Clearance`, `Width`, `Via`,
  `SupplyNets`, `DiffPairsRouting` и т.п.).
- `--all` — включить отключённые правила.

Ответ:

- `rule_count`, `supply_nets`, `rules[]`;
- правило: `kind`, `name`, `enabled`, `priority`, `scope1`, `scope2`,
  `net_scope`, `layer_kind`, `comment`;
- геометрические поля: `gap_mm`, `clearance_mm`, `min_width_mm`,
  `pref_width_mm`, `max_width_mm`, `min_hole_mm`, `pref_hole_mm`,
  `max_hole_mm`, `min_mm`, `max_mm`, `pref_gap_mm` и др.;
- для supply-правил: `voltage_raw`, `supply_net`.

---

## notes

Достаёт свободный текст и заметки со схемы.

```bash
./altium-bridge notes project.PrjPcb
./altium-bridge notes project.PrjPcb --raw
```

Аргументы:

- `prj` — путь к `.PrjPcb`.
- `--raw` — дополнительно вывести все текстовые строки title-block.

Ответ:

- без `--raw`: `note_count`, `notes[]` (строки, не начинающиеся с `=`);
- с `--raw`: `notes[]` и `texts[]`.

---

## check

Встроенные проверки проекта. Каждая находка содержит evidence — данные,
на которых она основана.

```bash
./altium-bridge check project.PrjPcb
./altium-bridge check project.PrjPcb --only voltage,nominals
./altium-bridge check project.PrjPcb --assert examples/combi-bioler.asserts
```

Аргументы:

- `prj` — путь к `.PrjPcb`.
- `--only LIST` — список проверок через запятую:
  `nominals`, `voltage`, `unconnected`, `rail_islands`,
  `voltage_domains`, `vccio_select`, `dnp_backfeed`,
  `connector_identity`, `pin_function`.
- `--rail-map FILE` / `--config FILE` — карта рельсов/доменов и путь к pinout.
- `--pinout FILE` — pin definition SOM (CSV/XLSX/JSON).
- `--variant NAME` — применить вариант монтажа.
- `--format json|md` — JSON (по умолчанию) или Markdown-отчёт.
- `--assert FILE` — добавить assert-файл (можно повторять).

Встроенные проверки:

- **nominals** — значение компонента против `Comment`/`Value`/part number,
  неразрешённые `=Formula`, DNP-компоненты.
- **voltage** — рейтинг напряжения компонента против напряжения цепи.
  Напряжение цепи берётся из supply-правил платы, таблицы имён
  (`3V3`, `+5`, `GND`...) или из AC-DC преобразователя
  (`n VAC * 1.414`).
- **unconnected** — установленные компоненты без цепей и power-выводы
  без цепи.
- **rail_islands** — почти-дубли имён силовых цепей, где у одной есть
  только источник, а у другой только нагрузки (`3V3_XCO1` /
  `3V3_XCO_1`).
- **voltage_domains** — домен пина SOM против питания приёмника; умеет
  проходить через последовательные резисторы и различать стороны
  level shifter.
- **vccio_select** — `VCCIO*_CTRL/*_SEL`: дефолт при NC/floating и
  наличие драйвера.
- **dnp_backfeed** — DNP-резистор между высоким рельсом и низковольтной
  EN/IO-цепью.
- **connector_identity** — pin count символа против pin definition и
  единый sheet для SOM-разъёмов.
- **pin_function** — имя цепи (`PERST`, `CLKREQ`, `CAN`, ...) против
  назначенной/альтернативных функций пина.

Ответ:

- `checks[]`, `counts {error, warning, info}`, `findings[]`;
- находка: `severity`, `check`, `designator`, `message`, `evidence`;
- в `evidence` для новых проверок есть `rule_id` (`VOLT-02`, `DOM-01`,
  `DOM-03`, `DNP-01`, `CONN-07`, `CONN-08`) и, где нужно, `status: verify`.

Код возврата `1`, если есть хотя бы одна находка `error`.

---

## variants

Показывает варианты монтажа проекта и список компонентов с `Kind=1`
(Not Fitted / DNP). Источник — секции `[ProjectVariantN]` в `.PrjPcb`;
файл `.PrjPcbVariants` — это OLE-контейнер для служебных/символьных данных,
а не список DNP.

```bash
./altium-bridge variants project.PrjPcb
./altium-bridge netlist project.PrjPcb --variant default
```

Ответ: `current_variant`, `variants[]` с `name`, `is_current`, `dnp[]`,
`dnp_count`, `variation_count`.

---

## pinout

Импортирует pin definition SOM/SoC в компактный JSON, который читают
`netlist --pinout` и `check --pinout`.

```bash
./altium-bridge pinout import "iCORE-3588Q Pin Definition.csv" -o som-pinout.json
```

CSV читается через `csv.reader(delimiter=';')` и поддерживает многострочные
alt-функции. XLSX требует `openpyxl`; без него используйте CSV.

---

## assert

Выполняет пользовательские правила из текстового файла.

```bash
./altium-bridge assert project.PrjPcb examples/combi-bioler.asserts
printf 'net "+5" : voltage == 9\n' | ./altium-bridge assert project.PrjPcb --stdin
```

Аргументы:

- `prj` — путь к `.PrjPcb`.
- `files...` — один или несколько assert-файлов.
- `--stdin` — дополнительно читать правила из stdin.

Грамматика:

```text
[severity:] <subject> <selector> : <field> <op> <value>
```

Примеры:

```text
net "+5" : voltage == 5
comp "C4" : voltage_rating >= @net_voltage
comp "R*" : value ~= @part_number
all comps : dnp == false
```

Субъекты: `net`, `comp`, `all nets`, `all comps`. В именах допустим glob `*`.

Поля:

- `net`: `voltage`, `terminal_count`, `is_ground`, `is_power_rail`,
  `sheets`, `auto_named`;
- `comp`: `value`, `part_number`, `comment`, `voltage_rating`,
  `footprint`, `fitted`, `dnp`, `net_voltage`.

Операторы: `==`, `!=`, `>`, `>=`, `<`, `<=`, `~=`, `matches`, `is`,
`is not`. Значения: число, `16V`, `true`/`false`, строка в кавычках или
ссылка `@field` на поле того же субъекта.

Ответ: `files`, `counts`, `findings[]`. Код возврата `1` при `error`.

---

## check-clearance

Проверяет зазоры между медью на одном слое для разных цепей.

```bash
./altium-bridge check-clearance --prj project.PrjPcb
./altium-bridge check-clearance --pcb board.PcbDoc --gap 0.8
./altium-bridge check-clearance --prj project.PrjPcb --max-violations 20
```

Аргументы:

- `--prj` — путь к `.PrjPcb`.
- `--pcb` — путь к `.PcbDoc`.
- `--gap MM` — принудительный зазор, перекрывает правила платы.
- `--default-gap MM` — зазор, если правил нет (по умолчанию `0.2`).
- `--min-width MM` — игнорировать дорожки тоньше указанной ширины.
- `--max-violations N` — ограничить число нарушений (по умолчанию `200`).

Ответ:

- `summary`: `copper_items`, `layers_checked`, `rules_found`,
  `applied_gap_mm`, `gap_forced`, `violation_count`, `truncated`;
- `violations[]`: два объекта, слой, фактическое расстояние и требуемый зазор.

Это геометрическая проверка, а не полноценный DRC Altium.

---

## edit-pcb

Применяет JSON-спеку маршрутизации к копии платы и сохраняет новый `.PcbDoc`.

```bash
./altium-bridge edit-pcb --prj project.PrjPcb \
  --route examples/route-sample.json \
  -o routed.PcbDoc

./altium-bridge edit-pcb --pcb board.PcbDoc \
  --route spec.json \
  -o /dev/null --no-save
```

Аргументы:

- `--prj` — путь к `.PrjPcb`.
- `--pcb` — путь к исходному `.PcbDoc`.
- `--route FILE` — JSON-спека (обязательно).
- `--output`, `-o` — выходной `.PcbDoc` (обязательно).
- `--no-save` — только проверить спеку, файл не писать.

Формат спеки (все координаты и размеры в мм):

```json
{
  "tracks": [
    {"start_mm": [10, 10], "end_mm": [20, 10],
     "width_mm": 0.25, "layer": "Top Layer", "net": "GND"}
  ],
  "vias": [
    {"position_mm": [20, 10], "diameter_mm": 0.6, "hole_size_mm": 0.3,
     "net": "GND", "layer_start": "Top Layer", "layer_end": "Bottom Layer"}
  ],
  "regions": [
    {"outline_points_mm": [[0, 0], [10, 0], [10, 10], [0, 10]],
     "layer": "Top Layer", "net": "GND", "kind": "copper"}
  ]
}
```

Ответ:

- `source`, `output`, `units`;
- `report {added_tracks, added_vias, added_regions, errors}`.

Код возврата `1`, если в `report.errors` есть ошибки. Заливка меди и
перестройка существующей трассировки не выполняются.

---

## render

Рендерит плату или схему в SVG.

```bash
./altium-bridge render --kind pcb --prj project.PrjPcb -o board.svg
./altium-bridge render --kind sch --prj project.PrjPcb -o schematic.svg
./altium-bridge render --kind sch --prj project.PrjPcb --sheet "..." -o page.svg
```

Аргументы:

- `--kind pcb|sch` — что рендерить (по умолчанию `pcb`).
- `--prj` — путь к `.PrjPcb`.
- `--pcb` — путь к `.PcbDoc` для `--kind pcb`.
- `--sheet` — reference физической страницы для рендера схемы.
- `--output`, `-o` — путь к SVG. По умолчанию `/tmp/altium-render.svg`.

Ответ: `source`, `svg_path`, `svg_bytes`.

Команда пишет SVG на диск и возвращает JSON с путём. Удобно для визуальной
проверки платы или схемы после изменений.

---

## diff

Семантически сравнивает netlist двух проектов по связям, а не по строкам.

```bash
./altium-bridge diff A/project.PrjPcb --against B/project.PrjPcb
./altium-bridge diff A/project.PrjPcb --against B/project.PrjPcb --format text
./altium-bridge diff A/project.PrjPcb --baseline A_old/project.PrjPcb --net +3V3
```

Аргументы:

- `prj` — проект стороны A.
- `--against FILE` — проект стороны B.
- `--baseline FILE` — альтернатива `--against`.
- `--net SUBSTRING` — ограничить diff цепями с подстрокой.
- `--no-enrich` — без обогащения netlist.
- `--variant NAME` — вариант для стороны A.
- `--against-variant NAME` — вариант для стороны B.
- `--format json|text` — JSON (по умолчанию) или текст.

JSON-ответ:

- `nets_added[]`, `nets_removed[]`;
- `nets_changed[]`: `net`, `added_pins[]`, `removed_pins[]`, `before[]`,
  `after[]`;
- `components_added[]`, `components_removed[]`;
- `components_value_changed[]`: `designator`, `before`, `after`;
- `counts`.

Текстовый формат печатает короткие строки `nets added`, `nets removed`,
`~ net: +[...] -[...]` и изменения компонентов.

---

## Что появится в MCP-версии

Планируемый MCP-сервер должен предоставить те же операции как отдельные
tools с JSON-схемами аргументов и ответов. Пока используйте CLI напрямую.
