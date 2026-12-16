# План: метаданные цепей (напряжение/домен) и проверки на их основе

Статус: базовый P0/P1 реализован; см. блок ниже и CLI-примеры.
Основание: ревью `tpk-mcu` (SOM RK3588). Главные находки — не в топологии, а в **сопоставлении домена пина SOM с фактическим рельсом/сдвигом** и в **почти-дублях имён цепей** (`3V3_XCO1` vs `3V3_XCO_1`).

**Статус: базовый P0/P1 реализован (2026-12-17).**

Реализовано:
- `netlist --with-voltages --with-domains --rail-map/--pinout`: `nominal_v`,
  `min_v/max_v`, `voltage_basis`, `voltage_confidence`, `voltage_evidence`,
  `domain`, `source[]`, `loads[]`, `net_flags[]`, верхнеуровневый `rail_map[]`.
- `check --only rail_islands,voltage_domains,vccio_select,dnp_backfeed,connector_identity,pin_function`.
- `pinout import <csv|xlsx> -o som-pinout.json` (CSV с `;` и многострочными
  alt-функциями; XLSX при наличии `openpyxl`).
- Markdown-отчёт `check --format md`.
- Проверки на реальном `tpk-mcu`: `J1.52/54` (selectable domain vs CAN
  transceiver 3.3 V), `J3.80` (VCCIO5_CTRL NC -> 1.8 V), `R190/R271` (DNP
  back-feed), `J1.34` (PERST vs WAKEN).

Осталось (P2):
- автоматический budget graph и `over_budget` по токам;
- точная идентификация стороны/направления произвольных level shifter;
- проверка swap `_P/_N` и `_RX/_TX` как отдельный checker;
- кэш netlist/pinout для больших проектов;
- `review --config --format md` как единая команда.

## 1. Что уже есть

- `netlist` отдаёт `name`, `terminal_count`, `pins_by_designator`, `terminals`, `is_power_rail`, `is_ground`, `power_port_texts`, `supply_rule`.
- `analysis.infer_net_voltages()` уже умеет выводить вольтаж из:
  1) PCB-правил `SupplyNets` (если есть `voltage`),
  2) имени рельса (`3V3`, `+5`, `VCC1V8`, …),
  3) DC-шины AC-DC (VAC × 1.414 на пине `DRAIN`).
- `check_voltage` использует это для проверки рейтинга деталей.
- `enrich.annotate_net()` добавляет `is_power_rail`/`is_ground`/power-port-стили.
- `check` уже имеет каркас `Finding(severity, check, designator, message, evidence)`.

**Вывод:** не нужно строить с нуля. Нужно (а) вынести `infer_net_voltages` в публичный netlist-контракт, (б) добавить внешнюю карту рельсов и pinout SOM, (в) добавить проверки, которые мы делали руками.

## 2. Чего не хватило на tpk-mcu

1. `VCCIO5`, `VCCIO_SD_S0`, `VCCA_RK806`, `VCC_1V8_S0` — внутренние/переключаемые рельсы SOM. По имени не выводятся; нужна внешняя карта.
2. `VCCIO5_CTRL` (`J3.80`) — не рельс, а **вход выбора**; нужно знать дефолт (NC → 1.8 В) и все нагрузки домена.
3. `J1.52/54` — домен `VCCIO_SD_S0`, а дальше `SN65HVD231` с VCC 3.3 В. Нужна проверка «домен пина vs рельс приёмника».
4. `3V3_XCO1` / `3V3_XCO_1` — почти-дубли; нужна нормализация имён и поиск «источник без нагрузки + нагрузка без источника».
5. `J1.34` — по pinout `WAKEN`, на схеме `PERST`; нужна сверка имени цепи с функциями пина.
6. `R190/R271` — DNP-подтяжки к 5 В на цепи 1.8 В; нужна проверка «DNP-обратное питание».
7. `J2` — 4-й разъём SOM (`CONN4`), а не мезонин; нужна проверка идентичности разъёма (`library_ref`, `pin_count`, `sheet`), а не только designator.

## 3. Предлагаемая модель данных

### 3.1. Net metadata (добавить в `netlist.nets[]`)

```json
{
  "name": "VCCIO5",
  "nominal_v": 1.8,
  "voltage_basis": "som_pinout",      // supply_rule | rail_name | acdc | som_pinout | config | unknown
  "voltage_confidence": "high",       // high | medium | low | unknown
  "domain": "io_1v8",                 // power | io_1v8 | io_3v3 | io_vccio5 | io_vccio_sd | analog | ac | ground | unknown
  "is_power_rail": true,
  "is_ground": false,
  "source": [{"designator": "J4", "pin": "1", "role": "som_output"}],
  "loads": [{"designator": "U21", "pin": "28", "role": "vccio"}],
  "flags": ["selectable", "som_internal"],
  "voltage_evidence": "CSV: VCCIO5_CTL NC -> 1.8V (default)"
}
```

Правила:
- `nominal_v` — только число или `null`; не угадывать.
- `voltage_basis` — обязателен, если `nominal_v != null`.
- `unknown` — нормальное значение; `--strict` может делать его ошибкой для критичных пинов.
- `domain` — не выводить только из вольтажа: 3.3 В может быть `io_3v3` или `analog` (VDDA/AVDD/VREF).

### 3.2. Terminal metadata (добавить в `terminals[]`)

```json
{
  "designator": "J1", "pin": "52", "pin_name": "CAN0_RX_M1",
  "pad_type": "I/O", "io_pull": "10K", "io_domain": "VCCIO_SD_S0",
  "function": "SDMMC_CLK", "alt_functions": ["..."],
  "direction": "in", "electrical_type": "bidirectional"
}
```

Для SOM-пинов это берётся из pinout CSV/XLSX; для остальных — из символа (если altium_monkey отдаёт electrical type).

### 3.3. Конфиг ревью (`altium-review.yaml`)

```yaml
som:
  pinout: iCORE-3588Q Pin Definition 20231102.csv
  connectors: {J1: J1, J2: J2, J3: J3, J4: J4}
  rails:
    VCCIO5:
      volts: 1.8
      basis: som_default
      control_pin: J3.80
      default_when_nc: 1.8
      max_volts: 3.3
    VCCIO_SD_S0:
      volts: 3.3
      basis: som_config
      note: "auto 1.8/3.3; для CAN0 нужен 3.3"
rails:
  VCC_1V8_S0: {volts: 1.8, source: D1}
  VCC_1V8_S3: {volts: 1.8, source: J4.1/3, max_ma: 500}
  VCC_3V3_S3: {volts: 3.3, source: J4.2/4, max_ma: 800}
budget:
  U5: {net: VDDIO, i_typ_ma: 50, i_max_ma: 80}
checks:
  strict_unknown_domains: [J1, J2, J3, J4]
```

## 4. CLI

```text
netlist --with-voltages --with-domains --rail-map altium-review.yaml
check   --voltage-domains --pinout <csv> --rail-map <yaml>
check   --rail-islands
check   --net-typos
check   --dnp-backfeed
rails   --graph --budget <yaml>
pinout  import <csv|xlsx> --connector J1..J4 --out som.json
check   --format md --group-by severity
```

Новые ключи должны работать и без PCB: `SupplyNets` — бонус, не обязательное условие.

## 5. Проверки

### VOLT-01. Провенанс напряжения (Info/Verify)
Каждая цепь с `nominal_v` имеет `basis`, `confidence`, `evidence`. Цепи без источника — `unknown`, а не 0.

### VOLT-02. Почти-дубли и «острова» рельсов (Critical)
- Нормализовать имена: убрать `_`, `-`, `+`, регистр; `V`/`V0`/`VCC`; `3V3` ↔ `3.3V`.
- Пары с similarity ≥ 0.9, где один рельс — «источник без нагрузки», другой — «нагрузка без источника» → `rail_island_pair`.
- Acceptance: `3V3_XCO1` ↔ `3V3_XCO_1`.

### DOM-01. Домен пина SOM vs рельс приёмника (Critical)
- Вход: pinout CSV (`IO Power domain`) + netlist + rail map.
- Для каждого пина SOM: `io_domain` → `nominal_v`; найти дальний компонент/сторону сдвига; проверить `Vih/Vddio/abs max`.
- Флаги: `domain_mismatch`, `missing_shift`, `overvoltage`.
- Acceptance: `J1.52/54` (VCCIO_SD_S0 vs SN65HVD231 3.3 В).

### DOM-02. Стороны level shifter (Critical)
- Детект трансляторов по value/description (`RS0102`, `TXB010x`, `SN74LVC1T45`, `74LVC`, …).
- Для каждого канала: `A_rail`, `B_rail`, `direction`, `open_drain`.
- Флаг, если SOM-пин в домене X приходит на сторону с рельсом Y.
- Acceptance: `VCCIO5` (1.8) на низкой стороне `DD13/DD17/DD18`.

### DOM-03. VCCIO-select (Critical)
- Найти `*_CTL`/`*_SEL` пины в pinout; проверить дефолт при NC/floating, все нагрузки домена, max voltage.
- Флаг, если при альтернативном положении есть перегрузка.
- Acceptance: `J3.80` NC → 1.8; при 3.3 — 30 пинов VCCIO5 перегружены.

### PWR-01. Источник/нагрузка/бюджет (Major)
- Для каждого рельса: source (regulator output / SOM output / connector input), loads (power pins), Σ I.
- `--budget` YAML; без токов — `unknown`, не «ОК».
- Флаг: `no_source`, `no_load`, `over_budget`, `near_duplicate`.

### NET-06. Кандидаты в опечатки (Major)
- Fuzzy-пары имён (Levenshtein/Jaccard) + совпадение вольтажа/класса.
- Не авто-исправлять; выдавать `suggested_pair`.

### CONN-07. Функция пина vs имя цепи (Critical/Verify)
- Если имя цепи содержит функцию (`PERST`, `CLKREQ`, `RX`, `TX`, `SCL`, `SDA`, `CAN`), проверить, что она есть в `alt_functions` пина.
- Иначе — `function_mismatch` + `verify`.
- Acceptance: `J1.34` (`PERST` на `WAKEN`), `J1.64` (`HDMI0_TX_ON` на `CLKREQ`).

### CONN-08. Идентичность разъёма (Critical)
- Перед pin-mapping: `library_ref`, `pin_count`, `physical_sheet_id`.
- Флаг `connector_identity_mismatch`.
- Acceptance: `J2` = `FF3588Q_CONN4`, 100 pin, а не мезонин.

### DNP-01. Обратное питание через DNP (Critical)
- Для каждого DNP-резистора: если он соединяет цепь выхода SOM/SoC с более высоким рельсом — `must_stay_dnp`.
- Проверить, что DNP-флаг реально стоит в варианте.
- Acceptance: `R190/R271`.

## 6. Этапы

1. **Net voltage в netlist + rail map** — 0.5–1 день.
   - `enrich.annotate_net`: `nominal_v/domain/source/loads`.
   - `netlist --with-voltages --rail-map`.
   - `check --voltage-domains` (пока только по имени/карте).
2. **Pinout import + DOM-01/CONN-07/CONN-08** — 1–2 дня.
   - CSV/XLSX → JSON; multiline CSV; `library_ref`/pin count.
3. **VOLT-02 + DNP-01** — 0.5–1 день.
   - Почти-дубли, острова, DNP-обратное питание.
4. **DOM-02 (level shifters)** — 1–2 дня.
   - Словарь трансляторов; A/B rails; direction.
5. **PWR-01 budget graph** — 1 день (нужны токи).
6. **Markdown-отчёт + rule_id** — 0.5 дня.

## 7. Acceptance на tpk-mcu

- `3V3_XCO1` / `3V3_XCO_1` → `rail_island_pair`.
- `J1.52/54` → `domain_mismatch` (VCCIO_SD_S0 vs 3.3 В).
- `J3.80` → selectable domain, default 1.8, 30 loads.
- `R190/R271` → `must_stay_dnp`.
- `J1.34` → `function_mismatch` (PERST vs WAKEN).
- `J2` → `connector_identity` OK (`CONN4`, 100 pin).

## 8. Ограничения и подводные камни

- **Не угадывать.** Если рельс не в карте и не выводится — `unknown`.
- **Вольтаж ≠ домен.** `3.3V` может быть `io_3v3` или `analog`; нужен класс цепи.
- **Имена цепей ненадёжны.** `VCCIO5`, `VCCIO_SD_S0` не содержат вольтаж; нужен pinout/карта.
- **Designator не уникален по смыслу.** Проверять `library_ref`/`pin_count`/`sheet`.
- **CSV с многострочными полями.** Только `csv.reader(delimiter=';')`.
- **PCB не обязателен.** `SupplyNets` — дополнительный источник, не условие.
- **Производительность.** Кэш по хешу файлов; `--no-enrich` оставить быстрым путём.
