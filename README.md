<p align="center">
  <img src="assets/logo_256.png" alt="Pearl Miner" width="160">
</p>

<h1 align="center">Pearl Miner GUI</h1>

<p align="center">
  Удобная графическая оболочка для майнинга <b>Pearl (PRL)</b> через <b>OneZeroMiner 1.8.7</b> (алгоритм <code>pearlhash</code>) на пуле <b>Kryptex</b>.<br>
  Тёмная тема, русский интерфейс, один файл <code>.exe</code> — Python для работы не нужен.
</p>

![Скриншот Pearl Miner GUI](docs/screenshot.png)

## Возможности

- **Лимит памяти 10% / 50% / 90% / 100%** (`--max-memory`): ограничивает **видеопамять** под майнер (10% — для игр и видео, 50–90% — повседневные задачи, 100% — максимум). На загрузку вычислительных ядер GPU лимит не влияет — во время майнинга видеокарта всё равно загружена почти на 100%; чтобы освободить её, нажмите **Пауза**.
- **Память GPU**: в шапке блока лимита показывается, сколько видеопамяти реально занято — `занято / всего МБ (%)`.
- **Пауза / Продолжить** одной кнопкой (через API OneZeroMiner) — майнинг встаёт за секунды, видеокарта полностью освобождается для игры.
- **Живая статистика майнера**: хешрейт, потребление (Вт), температура ядра и памяти, кулер, шары (принятые / отклонённые / невалидные), частоты ядра и памяти.
- **Баланс на пуле Kryptex**: общий баланс, подтверждено, в созревании, выплачено всего, последняя выплата, прогресс до порога выплаты (1 PRL).
- **Доход в деньгах**: сколько выходит в **секунду / минуту / час / сутки** в долларах и рублях — по текущему хешрейту, курсу PRL и оценке пула (`estimated_profit_day`).
- **Лог майнера** с фильтрацией и подсветкой, статус с таймером аптайма.
- **Настройки** кошелька, пула и воркера сохраняются в `%LOCALAPPDATA%\PearlMiner\miner_gui_config.json`.
- **Автозапуск** с Windows: галочка в установщике или параметр `--autostart`.
- **Логотип** (золотая жемчужина с буквой K) — в окне, на иконке exe и в установщике.

## Установка

Готовые файлы лежат в разделе **[Releases](../../releases)**:

| Файл | Что это |
|---|---|
| `PearlMinerGUI-Setup-1.0.1.exe` | Установщик (Inno Setup): ярлыки в меню «Пуск» и (опционально) на рабочем столе, опциональный автозапуск, штатное удаление. Устанавливается в профиль пользователя (`%LOCALAPPDATA%\Programs\PearlMiner`), права администратора не нужны. |
| `PearlMinerGUI.exe` | Портативный вариант — **один файл**, майнер и все ресурсы упакованы внутрь (PyInstaller onefile). Просто запустите; настройки создаются в `%LOCALAPPDATA%\PearlMiner`. |

> Внутри `PearlMinerGUI.exe` уже лежит `onezerominer.exe`, поэтому отдельный `pearl.bat` и папка с майнером не нужны.

### Первый запуск

1. Запустите `PearlMinerGUI.exe`.
2. Нажмите **Настройки** и укажите **свой кошелёк Pearl** (по умолчанию подставлен кошелёк автора — замените его на свой!), пул `stratum+tcp://prl.kryptex.network:7048` и имя воркера.
3. Выберите лимит памяти и нажмите **Запустить**.

## Как это устроено

- `pearl_miner.py` — исходный код приложения (Python 3.12 + tkinter). Обычный `.py`; окно консоли не появляется, потому что при сборке используется `--windowed`, а при запуске из исходников — `pythonw.exe pearl_miner.py` (расширение `.pyw` — это тот же `.py`, но ассоциированное с `pythonw.exe`; в проекте оно не нужно).
- `onezerominer.exe` (версия 1.8.7) при сборке упаковывается внутрь одного exe (`--add-binary`) и запускается дочерним процессом без консольного окна; в исходниках репозитория бинарник майнера не хранится.
- Управление — через локальный API OneZeroMiner (`127.0.0.1:3001`, запускается с `--api-control`): `/pause`, `/resume`, `/exit`, статистика с `/`.
- Занятая видеопамять берётся у `nvidia-smi` (устанавливается вместе с драйвером NVIDIA) — показывает общее потребление VRAM, включая другие приложения.
- Баланс, доходность и курс берутся с публичных API:
  - `https://pool.kryptex.com/prl/api/v1/miner/balance/<wallet>`
  - `https://pool.kryptex.com/prl/api/v1/miner/payouts/<wallet>/stats`
  - `https://pool.kryptex.com/prl/api/v1/miner/payouts/<wallet>`
  - `https://pool.kryptex.com/prl/api/v1/pool/stats` (`estimated_profit_day` — PRL в сутки на 1 H/s)
  - `https://pool.kryptex.com/api/v1/rates` (PRL/USD и USD/RUB), запасной вариант — CoinGecko.
- Доход считается как `хешрейт (H/s) × estimated_profit_day × курс PRL`; обновляется каждую секунду вместе со статистикой майнера, курс и данные пула — раз в минуту.

## Сборка из исходников

Нужны: Windows 10/11 x64, Python 3.12, [Inno Setup 6](https://jrsoftware.org/isinfo.php) (для установщика).

```powershell
python -m pip install -r requirements-build.txt
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

`build.ps1` сам:
1. найдёт `onezerominer.exe` рядом (или скачает официальный `onezerominer-win64-1.8.7.zip` с GitHub и сверит SHA-256);
2. соберёт `dist\PearlMinerGUI.exe` через PyInstaller (`--onefile --windowed`, иконка, версия, ресурсы и майнер внутри);
3. соберёт установщик `dist\PearlMinerGUI-Setup-1.0.1.exe` через Inno Setup.

Параметры: `-Version 1.0.1`, `-MinerExe путь\onezerominer.exe`, `-Python путь\python.exe`, `-SkipInstaller`.

Вручную тем же PyInstaller (`-F` = onefile, `-w` = без консоли, `-i` = иконка) это выглядит так:

```powershell
# onezerominer.exe положен в папку onezerominer\ рядом с pearl_miner.py
python -m PyInstaller -F -w -i assets\logo.ico -n PearlMinerGUI `
  --add-binary "onezerominer\onezerominer.exe;." `
  --add-data "assets;assets" `
  --version-file build\version_info.txt `
  --distpath dist --workpath build\pyi --specpath build `
  pearl_miner.py
```

`build.ps1` просто делает это автоматически (плюс сам находит/скачивает майнер и собирает установщик Inno Setup).

Пересоздать логотип: `python tools\make_logo.py` (нужен Pillow).

### GitHub Actions

Workflow `.github/workflows/build.yml` собирает exe и установщик на каждый push/PR (артефакты) и автоматически прикрепляет оба файла к GitHub Release при пуше тега вида `v1.0.0`.

## Про антивирус и SmartScreen

Честно: **установщик сам по себе не гарантирует тишину антивируса**. Причины ложных срабатываний у такого проекта:

- exe собран PyInstaller и **не имеет цифровой подписи**;
- внутри упакован майнер (`onezerominer.exe`) — эвристики часто ругаются на майнеры в одном файле;
- новый файл ещё не имеет репутации у Microsoft.

Что уже сделано, чтобы снизить количество ложных срабатываний:

- нормальный установщик Inno Setup (а не «голый» exe) с деинсталлятором, ярлыками и версией;
- заполненные метаданные версии файла (CompanyName, ProductName, FileDescription, OriginalFilename, версия);
- иконка и понятное имя процесса;
- установка в пользовательский профиль без запроса прав администратора.

Что реально решает проблему:

1. **Подпись кода (code signing)** — сертификат OV/EV удостоверяющего центра (например, Sectigo/DigiCert; для нового сертификата репутация SmartScreen набирается со временем) либо бесплатная подпись через **SignPath Foundation** для open-source проектов. Подписанный установщик и exe перестают выглядеть «безымянными».
2. Если Defender всё же удалил файл — отправить его в Microsoft как ложное срабатывание: <https://www.microsoft.com/en-us/wdsi/filesubmission> (выбрать «Software developer»).
3. Как временное решение — «Разрешить на устройстве» / добавить папку `%LOCALAPPDATA%\Programs\PearlMiner` в исключения.
4. Собирать exe самостоятельно из исходников (`build.ps1`) — тогда антивирус видит знакомый вам процесс сборки, а не скачанный файл.

> Антивирус может ругаться и на сам `onezerominer.exe` — это майнер, и такое поведение ожидаемо для майнингового ПО.

## Дисклеймер

Проект — неофициальная графическая оболочка. OneZeroMiner принадлежит его авторам ([OneZeroMiner/onezerominer](https://github.com/OneZeroMiner/onezerominer)). Доходность зависит от сети Pearl, сложности, курса и комиссии пула; цифры в интерфейсе — оценка, а не гарантия. Используйте на свой риск и соблюдайте законодательство своей страны.

## Лицензия

[MIT](LICENSE) © 2026 python-dikrylosov
