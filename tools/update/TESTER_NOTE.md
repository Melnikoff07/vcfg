# VCFG beta: updates, the daily check, crash reports

## English
- **Updates.** When you open the VCFG launcher it asks the update server whether a newer beta exists. If so, it shows what changed; **CROSS installs**, CIRCLE = later, SQUARE = never ask. Nothing installs without CROSS. A newer launcher PKG is still installed by hand.
- **Safe switch.** The three plugin files are checked (signature + SHA-256) and switched as one set; a power cut never leaves a mix.
- **Rollback.** 06 BETA, CIRCLE restores the previous version. If a game did not start on the new version, the launcher asks you whether to restore it.
- **Daily check in games.** Once a day, after a game has run for 3 minutes, the VCFG plugin asks the update server for the public update list (plain HTTP). The request carries no console ID, no game ID and no other data about you; it installs nothing and only shows "VCFG: update may be available - open the launcher".
- **Turn the check off:** put `0` into `/data/bb_probe/upd_check`, or set AUTO-CHECK: NEVER (06 BETA, SQUARE; this also stops the launcher's own check).
- **Crash reports are sent automatically (on by default, no prompt).** After a game crashed with VCFG, the next launcher start sends to the VCFG server (62.60.230.108): the game's CUSA number, the VCFG version, the crash record and VCFG's own start/config logs for that game (no console ID, no account, no saves).
- **Turn crash reports off:** 04 PLUGIN, press L2 ("NET TELEMETRY ... OFF"). Sending full logs (06 BETA, CROSS) is always your choice; those include an anonymous console number.

## Русский
- **Обновления.** При открытии лаунчер VCFG спрашивает сервер, есть ли новая бета. Если есть, показывает изменения; **КРЕСТ ставит**, КРУГ = позже, КВАДРАТ = не спрашивать. Без КРЕСТА ничего не ставится. Новый PKG лаунчера по-прежнему ставится вручную.
- **Надёжная замена.** Три файла плагина проверяются (подпись + SHA-256) и меняются только вместе; при отключении питания смеси версий не бывает.
- **Откат.** 06 BETA, КРУГ возвращает прошлую версию. Если игра не запустилась на новой версии, лаунчер сам предложит откат.
- **Проверка раз в день в игре.** Раз в сутки, когда игра идёт уже 3 минуты, плагин VCFG запрашивает у сервера обновлений публичный список (обычный HTTP). В запросе нет ни номера консоли, ни номера игры, ни других данных о вас; плагин ничего не ставит и только пишет "VCFG: update may be available - open the launcher".
- **Выключить проверку:** записать `0` в `/data/bb_probe/upd_check` или включить AUTO-CHECK: NEVER (06 BETA, КВАДРАТ; это выключает и проверку в лаунчере).
- **Отчёты о вылетах отправляются сами (включено по умолчанию, без вопроса).** После вылета игры с VCFG лаунчер при следующем запуске отправляет на сервер VCFG (62.60.230.108): номер игры CUSA, версию VCFG, запись о вылете и логи запуска/настроек VCFG для этой игры (без номера консоли, учётной записи и сохранений).
- **Выключить отчёты:** 04 PLUGIN, кнопка L2 ("NET TELEMETRY ... OFF"). Полные логи (06 BETA, КРЕСТ) отправляются только по вашему нажатию; в них есть анонимный номер консоли.
