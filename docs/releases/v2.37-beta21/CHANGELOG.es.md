[English](CHANGELOG.en.md)

# VCFG 2.37-beta21

**Beta. Experimental.** Esta beta activa funciones nuevas de memoria y fluidez en todos los juegos a la vez, para ver cuáles ayudan de verdad.

## Importante: no desactives FG si un juego se cierra

Si un juego se cierra o se congela con esta beta, **simplemente reinicia el juego. No desactives FG en el menú.**

- En el siguiente arranque VCFG desactiva por sí solo los experimentos de la beta para ese juego, y FG sigue funcionando como en la 2.37.
- En `probe.log` verás `BETA EXPERIMENTS OFF after crash #1`. Los experimentos quedan desactivados para ese juego hasta la próxima versión de VCFG.
- Cuenta como congelamiento si el juego no mostró ningún fotograma nuevo durante 10 segundos antes de que lo cerraras. Un juego que se detiene en sus primeros segundos cuenta a la segunda vez seguida que pasa, así que salir una sola vez en la pantalla de título no desactiva nada.
- Si desactivas FG a mano, perdemos el informe que nos dice qué experimento rompió el juego. Mejor envía un reporte de error (pestaña **04 PLUGIN**, mira el README).

## Memoria (sobre todo PS4 Pro a 1440p / 4K)
- Cuando un juego deja muy poca memoria de vídeo, los fotogramas generados pueden usar un tamaño menor (1080p, 900p o 720p) en lugar de que FG se detenga con "NO DISPLAY MEM".
- Un solo fotograma generado a 1080p como alternativa en salida de 1440p y 4K.
- FG puede tomar memoria del pool del sistema cuando el pool del propio juego está lleno.
- Una liberación de memoria más segura cuando el juego necesita recuperar su memoria.
- Algunos interruptores de memoria (early_first, gf_ladder, borrow, acq_probe, load_pause) aparecen como "on" en el registro, pero todavía no están activos. Llegarán en la próxima beta.

## Fluidez e imagen
- Menos fotogramas tardíos cuando la GPU está ocupada (post_budget, late_tail).
- Menos fotogramas generados rotos en fundidos y cambios bruscos de brillo (fade_hi).
- Un monitor de cadencia y un aviso "NO GPU HEADROOM" en el Advisor del launcher (CUSA02299).
- Flips sincronizados con la GPU para CUSA06381.
- CUSA01967: comportamiento más seguro cuando se acaba la memoria.

## Solo contador de FPS
- Nueva opción del launcher "With FG off: overlay only": el contador de FPS con FG desactivado, sin tocar la memoria de pantalla del juego. Útil en juegos donde FG se cierra o estropea la imagen. Esta opción requiere el PKG beta.

## Probado
- PS4 Pro, Beyond: Two Souls en partida: FG activo toda la sesión, de 30 a 60 fps en escenas ligeras, de 20 a 40 en escenas pesadas, sin cierres.
- PS4 Slim básica y PS4 Pro: la recuperación automática tras un cierre, un congelamiento y dos salidas tempranas.

## Problemas conocidos
- Los juegos de PS4 Pro en 4K sin memoria de vídeo libre (CUSA14835, CUSA07823, CUSA08308, CUSA23978) siguen funcionando sin FG.
- Los cierres por falta de memoria en algunos juegos de Unity, RDR2 y Ghost of Tsushima no están corregidos en esta beta.
- Usa un solo plugin VCFG. No lo combines con otros plugins de fotogramas por segundo o de escalado.

## Instalación
- **Actualización automática:** abre el launcher de VCFG y acepta "BETA PLUGIN UPDATE AVAILABLE" (CROSS). Después reinicia el juego por completo.
- **Volver a la 2.37:** pestaña **06 BETA** del launcher, CIRCLE (restaurar la versión anterior).
