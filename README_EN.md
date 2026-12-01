# ESP32-S3 RLCD 4.2 Weather Clock

In this fork QWeather is deprecated and not used. The firmware uses Open-Meteo only and needs no API Key or API Host. It displays US AQI and does not provide weather alerts. The public API is for non-commercial use. Data: [Open-Meteo](https://open-meteo.com/), [CAMS](https://atmosphere.copernicus.eu/); city lookup: [GeoNames](https://www.geonames.org/).

> **Language:** English (current) · [Chinese](README.md) · [Traditional Chinese](README_zh_TW.md) · [Japanese](README_JA.md)

This fork is a low-power weather-clock firmware for the **ESP32-S3** and a **4.2-inch RLCD display**. It provides weather, calendar, temperature/humidity history, aggregate clock, Xiaozhi AI, Codex usage, Claude usage, and Gemini usage pages. Wi-Fi is used on demand for provisioning, weather, daily sayings, NTP, diagnostics, and user-initiated OTA updates.

## Current Build: Multi-page Weather Clock + Manual OTA

- Configure primary/backup Wi-Fi and the NTP server through the setup portal.
- Open **System → Check Update** and press BOOT to check manually. If an update is available, press BOOT again within 60 seconds to install it.
- Weather, Daily Saying, Xiaozhi AI, Network Diagnostics, manual synchronization, and OTA run only after the corresponding user action or scheduled data refresh. OTA is never checked automatically.
- Weather, Picture Clock, Weather Board, Temperature/Humidity Clock, Calendar, Temperature/Humidity History, Aggregate Clock, Xiaozhi AI, Codex Usage, Claude Usage, and Gemini Usage can be disabled or reordered in Settings. Offline mode remains available for pages that do not require network data.
- OTA manifests for this fork are published from the `nariichi3322` branch; `main` remains reserved for upstream synchronization.

## Quick Links

**LVGL is the project's primary UI framework.** It manages page layouts, text, menus, and status widgets, while large clock digits, images, and charts use LVGL Canvas and custom drawing. The RLCD driver handles monochrome output and prioritizes partial refreshes to balance readability and power consumption.

- [Quick Guide](docs/User.md) · [Detailed User Guide](docs/User_Detailed.md)
- [Contributing Guide](CONTRIBUTING.md)
- [Security Policy](SECURITY.md)
- [Third-Party Notices](THIRD_PARTY_NOTICES.md)
- [Project License](LICENSE)
- [Minimum-power Power Demo](docs/Power%20Demo/README.md)
- [Device Simulation Preview](https://nariichi3322.github.io/ESP32-S3-RLCD-4.2/#screens)

## Related Projects

- [Official Waveshare ESP32-S3-RLCD-4.2 product page](https://www.waveshare.com/product/esp32-s3-rlcd-4.2.htm): official board overview, specifications, and purchasing information.
- [Official Waveshare ESP32-S3-RLCD-4.2 documentation](https://docs.waveshare.com/ESP32-S3-RLCD-4.2): interfaces, schematic, examples, and hardware resources.
- [ESP32-S3-RLCD-4.2_UP](https://github.com/wickenzh/ESP32-S3-RLCD-4.2_UP): OTA firmware mirror with available firmware and version information.
- [Open the web client](https://nariichi3322.github.io/ESP32-S3-RLCD-4.2/): convert images/GIFs, configure resources, verify and flash firmware, and read serial logs. [Source and guide](host_web/README.md).

## Source Layout

- `RLCD_CLOCK/`: ESP-IDF firmware, components, fonts, simulator and tests. Run `idf.py build` from this directory.
- `host_web/`: browser client. Pages publishes only website files and the latest 10 verified firmware releases.
- `firmware/`: OTA manifests; `docs/`: user guides and Power Demo; `previews/`: SDL previews.
- `.github/`: firmware builds and website deployment. Web updates deploy independently without creating firmware versions.

## Project Scope

The project targets a desktop weather clock intended to remain powered and readable for long periods. The design does not keep every subsystem active continuously. Wi-Fi, audio, high-frequency UI updates, and other expensive resources run only when the current feature needs them.

Core goals:

- **Always-readable display:** the RLCD retains visible information without continuous repainting.
- **Demand-driven power use:** page-specific updates stop when a page is hidden, and normal network sessions shut Wi-Fi down when finished.
- **Offline operation:** the RTC maintains time, and the device can enter offline mode without network configuration.
- **Stability first:** OTA, audio, display, and network tasks use explicit state and resource guards.
- **Maintainable structure:** pages, weather, configuration, audio, sensors, OTA, and Xiaozhi AI are maintained by responsibility.

## Nine Work Pages

The default order is shown below. Pages can be disabled or reordered in Settings, while the firmware always keeps at least one work page enabled.

1. **Weather Clock:** time, date, current weather, local temperature and humidity, battery, and status icons.
2. **Picture Clock:** local images, a large minute clock, and a daily saying; custom galleries support selectable rotation intervals.
3. **Weather Board:** city weather, air quality, humidity, wind, sunrise and sunset, and multi-day forecasts.
4. **Temperature/Humidity Clock:** high-contrast hours, minutes and seconds, local sensor data, trends, date, and lunar date.
5. **Calendar:** current-month calendar, lunar dates, festivals, and today highlighting; six-row months keep the current date visible.
6. **Temperature/Humidity History:** local temperature and humidity history with trend information.
7. **Xiaozhi AI:** local wake word, voice conversations, captions, spoken replies, one-shot alarms, Pomodoro timers, and weather-city configuration.
8. **Aggregate Clock:** a seconds-updating local clock that combines weather, forecast range, lunar date, and local sensor data.
9. **Codex Usage:** encrypted BLE display of Codex usage and quota status from the companion application.
10. **Claude Usage:** Claude Code 5-hour / 7-day rate limits, token totals, and running sessions over the same encrypted BLE link. See [companion/README.md](companion/README.md) to set up the companion.
11. **Gemini Usage:** Antigravity 5-hour / 7-day quota left for Gemini and third-party (3P) models over the same encrypted BLE link. The companion runs the read-only `agy /usage` command every 15 minutes; install and sign in to the Antigravity CLI first.
Every page follows a partial-refresh-first policy. Second-level pages update only changing digits, minute-level pages redraw only when time, data, or visible state changes, and hidden pages do not continue unnecessary rendering.

## Provisioning and Networking

Initial configuration is completed through the device setup portal:

- A primary Wi-Fi network and an optional backup network are supported. After repeated primary-network failures, the device can try the backup and promote it according to the existing failover policy.
- Online weather uses the public Open-Meteo APIs without an API key. A city is optional; leaving it blank enables IP-coordinate location.
- Weather location can use public-IP geolocation or a manually selected city configured through the setup portal, desktop client, or Xiaozhi AI.
- Without Wi-Fi, the user can enter a local date and time and start the device in offline mode.

Network activity is demand-driven:

- Weather Clock, Weather Board, and Aggregate Clock share cached Open-Meteo weather; forecast and missing-data updates are requested only when required, and startup prefetch for enabled pages is staggered.
- Picture Clock requests the daily saying only when needed.
- NTP runs during startup, manual synchronization, and scheduled time-maintenance points.
- OTA, Network Diagnostics, and manual synchronization run only after explicit user actions.
- Xiaozhi AI activates its voice and network session only on its page, then releases session resources when the page is left.
- Offline mode, low battery, provisioning, and OTA states block unsuitable background network work.

Weather and daily-saying data are cached. A temporary network failure does not erase existing content, and bounded retries with backoff prevent repeated Wi-Fi power cycling.

## Reminders and Interaction

- Two physical buttons handle page switching, menu movement, confirmation, return, and stopping alert audio.
- Hourly reminders, all-day reminders, and multiple volume levels are supported.
- Xiaozhi AI can configure one one-shot alarm and can start, replace, query, or cancel a Pomodoro timer.
- Alarm and Pomodoro state remain independent, with conflict protection for identical trigger times.
- The Xiaozhi energy-saving option returns to the first page after an idle period; an active Pomodoro timer suspends that automatic return.

## Low-power Design

The firmware reduces unnecessary work while keeping the display visible:

- ESP-IDF Dynamic Power Management and FreeRTOS Tickless Idle are enabled. The CPU can scale from `240MHz` down to `40MHz` when load permits, and idle windows automatically enter Light Sleep. Networking, audio, and OTA hold the required performance only while their PM Locks are active.
- Second-level pages use partial updates; static pages suspend periodic rendering when no event is pending.
- Temperature, humidity, battery, and history sampling are scheduled according to time of day and charging state.
- Weather, daily saying, NTP, and OTA work is staggered to avoid startup memory and Wi-Fi peaks.
- Audio codec resources are released after playback.
- The Wi-Fi icon follows the real radio state so persistent high-power networking remains visible.
- OTA keeps percentage, speed, and progress feedback while reducing display-update pressure during downloads.
- Low-battery mode switches to a minimal display and blocks expensive operations.

The standalone [Power Demo](docs/Power%20Demo/README.md) under `docs/Power Demo/` explores the minimum-power boundary with retained display output, minute-level wakeups, and minimal peripherals. It does not include the full settings, OTA, multi-page, or Xiaozhi feature set and is not part of the production firmware build.

## Hardware and Software

- Board: [Waveshare ESP32-S3-RLCD-4.2](https://www.waveshare.com/product/esp32-s3-rlcd-4.2.htm).
- MCU module: ESP32-S3-WROOM-1-N16R8 with 16MB Flash and 8MB PSRAM.
- Display: 4.2-inch 400 × 300 RLCD.
- Local devices: RTC, temperature/humidity sensor, battery ADC, and physical buttons.
- Audio: microphone, codec, power amplifier, and speaker for Xiaozhi AI and alert sounds.
- Network: Wi-Fi for provisioning, weather, daily saying, NTP, OTA, and diagnostics.
- Storage: NVS for network and user settings, plus a separate resource partition for replaceable assets.
- Development framework: ESP-IDF `v5.5.5`; graphical interface: LVGL `v8.4.0`.

## Source Layout

- `RLCD_CLOCK/main/`: application entry point and firmware business modules.
- `RLCD_CLOCK/components/`: board support, display, audio, resources, and third-party components.
- `RLCD_CLOCK/partitions.csv`: ESP32-S3 partition table.
- `RLCD_CLOCK/CMakeLists.txt`: ESP-IDF project entry point.
- `RLCD_CLOCK/sdkconfig.defaults`: default project configuration.
- `docs/`: user guides and the standalone Power Demo.
- `previews/`: every detailed SDL page preview and the generated contact sheets.
- `.github/`: public firmware build and source-release workflow.

See the [Contributing Guide](CONTRIBUTING.md) for build and contribution requirements. Start with the [Quick Guide](docs/User.md); see the [Detailed User Guide](docs/User_Detailed.md) for flashing, setup, page settings, and troubleshooting.

## OTA and Custom Resources

The device reads an OTA manifest and downloads the App image for its target locale. When a public version tag is published, the source repository builds four locale-specific App images and corresponding full-flash artifacts:

- `weather_clock_vX.X.X.bin`: Traditional Chinese App-only image; `_zh-CN.bin`, `_en.bin`, and `_ja.bin` are the other locale images for OTA or address-specific App flashing.
- `weather_clock_vX.X.X_*_merged.bin`: locale-specific complete image containing the bootloader, partition table, OTA data, speech models, and App for recovery or partition-layout changes.

OTA cannot update the partition table. v100.0.4 adds a `lang` partition and shrinks the `assets` partition, so devices using the v100.0.3 or earlier layout must first flash the matching `_merged.bin`; they must not use App-only OTA directly. Back up NVS settings and custom resources before a full flash. The desktop client can also write custom image resources; built-in assets remain available as a fallback when custom data is absent or invalid.

## Open-source Origin and Third-Party Licenses

The Xiaozhi AI page is ported and adapted from [`78/xiaozhi-esp32`](https://github.com/78/xiaozhi-esp32), using commit [`7b190b78e4f8dfef14126f6cd478c134b3cd3cd8`](https://github.com/78/xiaozhi-esp32/commit/7b190b78e4f8dfef14126f6cd478c134b3cd3cd8) as the fixed reference baseline.

`xiaozhi-esp32` is published by Shenzhen Xinzhi Future Technology Co., Ltd. and project contributors under the MIT License. Its copyright notice, complete MIT terms, and disclaimer are preserved in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md). The project's non-commercial license applies only to original work owned by this project's maintainer and does not override rights granted by third-party licenses.

## Contributing and Security

Before opening an issue or pull request, read:

- [Contributing Guide](CONTRIBUTING.md)
- [Security Policy](SECURITY.md)

Do not publish Wi-Fi passwords, tokens, NVS images, device private keys, absolute local paths, or private service endpoints in issues, logs, screenshots, or commits.

## Usage Restrictions

This project is provided only for personal study, research, evaluation, and other non-commercial purposes.

**Commercial use is strictly prohibited.**

Without prior written permission from the project owner, maintainer-owned original work may not be used in commercial products, paid services, bulk sales, resale, for-profit distribution, or any other commercial delivery. Third-party components remain governed by their original licenses. See [`LICENSE`](LICENSE) for the full terms.
