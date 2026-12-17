<!-- Banner: uncomment when docs/img/banner.png is added (see docs/img/README.md).
<p align="center"><img src="../img/banner.png" alt="VCFG" width="800"></p>
-->

<h1 align="center">VCFG</h1>

<p align="center"><b>Generación de fotogramas para juegos de PS4: de 30 fps a 60, como plugin de GoldHEN.</b></p>

<div align="center">

[English](../../README.md) ·
[简体中文](README.zh-CN.md) ·
[हिन्दी](README.hi.md) ·
**Español** ·
[العربية](README.ar.md) ·
[Français](README.fr.md) ·
[বাংলা](README.bn.md) ·
[Português (Brasil)](README.pt-BR.md) ·
[Русский](../../README_RU.md) ·
[Bahasa Indonesia](README.id.md)

</div>

<div align="center">

[![Última versión](https://img.shields.io/github/v/release/Melnikoff07/vcfg)](https://github.com/Melnikoff07/vcfg/releases/latest)
[![Licencia: MIT](https://img.shields.io/github/license/Melnikoff07/vcfg)](../../LICENSE)
[![Discord](https://img.shields.io/badge/Discord-join-5865F2?logo=discord&logoColor=white)](https://discord.gg/ARjeXpZAk)
[![Beta](https://img.shields.io/badge/beta-on%20Discord-orange?logo=discord&logoColor=white)](https://discord.gg/ARjeXpZAk)
[![Descargas](https://img.shields.io/github/downloads/Melnikoff07/vcfg/total)](https://github.com/Melnikoff07/vcfg/releases)

</div>

<!-- Sponsor buttons: uncomment when GitHub Sponsors and Buy Me a Coffee are set up; replace <handle>.
<p align="center">
  <a href="https://github.com/sponsors/Melnikoff07"><img src="https://img.shields.io/badge/Sponsor-GitHub-ea4aaa?logo=githubsponsors&logoColor=white" alt="Sponsor on GitHub"></a>
  <a href="https://buymeacoffee.com/<handle>"><img src="https://img.shields.io/badge/Buy%20me%20a%20coffee-FFDD00?logo=buymeacoffee&logoColor=black" alt="Buy me a coffee"></a>
</p>
-->

> [!WARNING]
> VCFG es gratis. No hay sitio web oficial ni versión de pago. No le pagues a nadie por él.
> VCFG es experimental. Úsalo bajo tu propia responsabilidad. Se recomienda jugar sin conexión y en modo de un jugador.

<!-- FG off / FG on grid: uncomment when docs/img/compare-1..4.jpg are added (see docs/img/README.md).
<table align="center">
  <tr>
    <td align="center"><img src="../img/compare-1.jpg" width="400" alt="FG desactivada y FG activada, ejemplo 1"><br><sub>CUSAxxxxx — FG desactivada / FG activada</sub></td>
    <td align="center"><img src="../img/compare-2.jpg" width="400" alt="FG desactivada y FG activada, ejemplo 2"><br><sub>CUSAxxxxx — FG desactivada / FG activada</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="../img/compare-3.jpg" width="400" alt="FG desactivada y FG activada, ejemplo 3"><br><sub>CUSAxxxxx — FG desactivada / FG activada</sub></td>
    <td align="center"><img src="../img/compare-4.jpg" width="400" alt="FG desactivada y FG activada, ejemplo 4"><br><sub>CUSAxxxxx — FG desactivada / FG activada</sub></td>
  </tr>
</table>
-->

Esto es una traducción. La versión de referencia es el [README en inglés](../../README.md). Las correcciones son bienvenidas.

**Versión actual: [v2.37](https://github.com/Melnikoff07/vcfg/releases/tag/v2.37).** Para instalar o actualizar, lee las notas de la versión que vayas a instalar.

## Qué hace VCFG

VCFG añade fotogramas generados a los juegos de PS4. Un juego a 30 fps se muestra a 60 Hz.

Es un plugin de GoldHEN con una aplicación. La aplicación instala el plugin y lo configura para cada juego.
Puedes activar o desactivar la generación de fotogramas (FG) en cada juego.

VCFG es experimental. Algunos juegos van bien, otros muestran artefactos y otros fallan y se cierran.

## Requisitos

- Una consola PS4: Base (Phat), Slim o Pro.
- GoldHEN en la consola, con los plugins activados (**GoldHEN → Settings → Plugins**).
- Una forma de instalar un PKG: el GoldHEN Package Installer.

## Instalación

1. Descarga `VCFG_vX.pkg` desde [Releases](https://github.com/Melnikoff07/vcfg/releases). Instálalo con el GoldHEN Package Installer, por ejemplo desde `/data/pkg`.
2. Activa **GoldHEN → Settings → Plugins**.
3. Abre **VCFG** desde la pantalla de inicio. Al abrirse, la aplicación:
   - copia los plugins en `/data/GoldHEN/plugins/`;
   - hace una copia de seguridad de `plugins.ini`;
   - añade los juegos compatibles a `plugins.ini`. Tus otros plugins se conservan.
4. Elige un juego en la aplicación:
   - cruz activa o desactiva la FG;
   - triángulo abre los ajustes del juego;
   - cuadrado inicia el juego.
5. Inicia el juego y espera unos 20 segundos. Después mantén pulsado **L3+R3 durante 3 segundos** para abrir el menú dentro del juego.

Los juegos marcados como **EXPERIMENTAL** están desactivados hasta que los actives tú.

Puedes cambiar los botones del menú en la aplicación: pestaña **03 OVERLAY**, **Menu hotkey**. El cambio se aplica la próxima vez que inicies el juego.

Para quitar VCFG, consulta [Desactivar o eliminar VCFG](#desactivar-o-eliminar-vcfg).

### Qué muestra el menú

- Las opciones que no pueden funcionar con tus otros ajustes se ocultan, tanto en el menú como en la aplicación. Por ejemplo, **Below 30 FPS** necesita Quality o Sharp.
- Algunas opciones muestran qué están haciendo en ese momento: **ACTIVE**, **READY**, **INERT** o **LIMITED**. La cabecera indica el motivo de la fila seleccionada.
- En `probe.log` se escribe una línea `options effective:` al iniciar, con cada cambio y cuando cambia un estado.

## Novedades de v2.37

- **Dos motores.** El motor nuevo convive con CLASSIC, el de la 2.36. `FG PATH` en la aplicación elige AUTO, NEW o CLASSIC para cada juego.
- **Force FG** mantiene la generación activa en juegos nativos a 60 FPS: el juego va a 30 y la FG lo lleva a 60.
- **Recuperación tras cierres por falta de memoria.** El siguiente inicio usa un modo de memoria más ligero.
- **Actualización de los plugins desde la aplicación.** Solo se instalan si lo confirmas. Puedes volver a la versión anterior.

Para actualizar, instala **VCFG_v2.37.pkg** desde [la página de la versión](https://github.com/Melnikoff07/vcfg/releases/tag/v2.37), abre VCFG desde la pantalla de inicio y después cierra el juego por completo y vuelve a iniciarlo.
Deja activo un solo plugin de VCFG.

La FG queda desactivada en **CUSA10237** y **CUSA19035**. Por ahora no son compatibles.

La lista completa de cambios y limitaciones está en las notas de la versión. Versiones anteriores: [CHANGELOG.md](../../CHANGELOG.md) (en inglés).

## ¿Funciona mi juego?

Mira la [tabla de compatibilidad](../COMPATIBILITY_PLAYERS.md) (en inglés). Muestra el estado y los FPS de cada juego probado.
El [informe completo de compatibilidad](../COMPATIBILITY.md) (en inglés) recoge los detalles y los problemas conocidos.

El resultado depende del CUSA ID, de la actualización del juego, del modelo de consola y del modo de salida.

¿Tu juego no está en la lista? Pruébalo y cuéntanoslo en Discord o con el [formulario de informe de juego](https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml).

## Prueba la beta

Las betas se publican primero en [Discord](https://discord.gg/ARjeXpZAk). Únete para recibir versiones tempranas y hablar con los testers.

Comparte tu resultado con el [formulario de informe de juego](https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml):
nombre del juego o CUSA ID, consola, FPS antes y después, y cualquier problema.

## Ayuda y comunidad

Haz preguntas y comparte tus pruebas en [Discord](https://discord.gg/ARjeXpZAk).

## Informar de un error

1. En la aplicación, abre la pestaña **04 PLUGIN** y pulsa triángulo (**DEBUG LOG**) para activar el registro de depuración.
2. Inicia el juego y haz que el problema vuelva a ocurrir.
3. Vuelve a la aplicación y pulsa círculo (**REPORT**) para guardar un informe. Si la aplicación muestra un ID de informe (`ID: #...`), apúntalo. Apunta también el **VCFG ID** que aparece en la cabecera de la aplicación.
4. Abre el [formulario de errores](https://github.com/Melnikoff07/vcfg/issues/new?template=bug.yml) y adjunta `vcfg_report.txt`. Está en tu memoria USB o en `/data/vcfg_report.txt` por FTP. Si puedes, adjunta también `/data/bb_probe/probe.log`.

> [!IMPORTANT]
> No publiques PSN ID, nombres de cuenta ni direcciones IP en los issues.

Qué contiene el informe:

- la versión de la aplicación, la del firmware y las de los juegos;
- `plugins.ini`, tus ajustes y la lista de archivos del plugin;
- un resumen automático de cada juego;
- los registros del plugin de los dos últimos inicios de juego.

Hay una pequeña «caja negra» que siempre está activa. Guarda las primeras y las últimas 80 líneas del registro de cada inicio de juego en `/data/bb_probe/trace-<TITLE>.txt`.
Así, el informe muestra dónde se detuvo el inicio de un juego aunque el registro de depuración estuviera desactivado.

## Preguntas frecuentes y solución de problemas

### El juego se cierra al iniciar

Desactiva VCFG para ese juego: selecciónalo en la aplicación y pulsa cruz para desactivar la FG. Después inicia el juego otra vez.

Si se sigue cerrando con la FG desactivada, la causa puede ser otro plugin o parche. Deja activo un solo plugin de VCFG.

Mantén VCFG desactivado en **CUSA10237** y **CUSA19035**. Por ahora no son compatibles.

### El menú dentro del juego no se abre

Espera unos 20 segundos después de iniciar el juego. Después mantén pulsado **L3+R3 durante 3 segundos**.

Si cambiaste **Menu hotkey** en la aplicación (pestaña **03 OVERLAY**), usa tus propios botones. El cambio se aplica la próxima vez que inicies el juego.

### La aplicación muestra «NEEDS UPDATE»

El plugin de la consola es más antiguo que la aplicación. La aplicación instala y actualiza el plugin al abrirse.

Para hacerlo otra vez, pulsa cruz (**INSTALL**) en **04 PLUGIN**. Después cierra el juego por completo y vuelve a iniciarlo.

### ¿Dónde están los registros?

- Informe: `/data/vcfg_report.txt`, o tu memoria USB.
- Registro del plugin: `/data/bb_probe/probe.log`.
- Caja negra: `/data/bb_probe/trace-<TITLE>.txt`.

Estos registros se quedan en la consola cuando desactivas o borras VCFG desde la aplicación.

### ¿Un juego a 30 fps irá a 60 estables?

VCFG duplica la tasa de fotogramas del juego. Solo tendrás 60 estables si el juego mantiene 30 estables.
Si el juego baja a 25, verás unos 50. VCFG no añade un número variable de fotogramas para completar hasta 60.

### ¿Funciona con parches de 60 fps?

Por defecto, no: cuando un juego ya va a 60 fps, VCFG normalmente no genera fotogramas.
Para usar la FG de todos modos, activa **Force FG** en el menú dentro del juego. Entonces el juego se limita a 30 fps y la FG genera hasta 60. Las comprobaciones de seguridad aún pueden desactivar la FG.

### Solo quiero el contador de FPS

Todavía no hay un modo que muestre solo el contador de FPS. Lo tenemos en la lista.

Si desactivas la FG de un juego en la aplicación, VCFG no se carga en ese juego, así que tampoco hay overlay.
En un juego que funciona con VCFG, puedes desactivar la FG en el menú dentro del juego (**L3+R3**) y dejar el overlay activo.

Si quieres un contador de FPS sencillo, sin generación de fotogramas, usa el de GoldHEN 2.3 o posterior: **Settings → ★ GoldHEN ★ → Game Overlay**. Funciona sin VCFG.

### Veo estelas alrededor de los objetos rápidos

Algo de estela en los bordes de los movimientos rápidos es una limitación conocida de los fotogramas generados.

Prueba otro modo: Quality, Fast o Sharp. Si sigue viéndose mal, envía un [informe](#informar-de-un-error) y un vídeo corto.

### El overlay dice que la FG está activa, pero el juego no se ve más fluido

En algunos juegos la generación se detiene tras una cinemática o una carga, por ejemplo cuando el juego envía más trabajo por fotograma del que VCFG puede procesar.

Envía el `probe.log` de esa sesión. El registro nos dice por qué se detuvo la FG.

### La aplicación mantiene VCFG desactivado en mi juego

Algunos juegos ocupan toda la memoria de vídeo antes de que se cargue VCFG. Entonces la generación no puede empezar, y la aplicación mantiene VCFG desactivado para proteger el juego.

En la [tabla de compatibilidad](../COMPATIBILITY_PLAYERS.md) (en inglés), estos juegos llevan la nota «FG off (low memory)».

## Desactivar o eliminar VCFG

En la aplicación, abre la pestaña **04 PLUGIN**. Pulsa cuadrado (**TURN OFF**) o pulsa R2 dos veces (**WIPE ALL**).

Los dos botones eliminan:

- los archivos del plugin VCFG;
- las entradas de VCFG en `plugins.ini` y las copias de seguridad de ese archivo;
- los ajustes, los datos de adaptación y los perfiles de VCFG.

Los dos botones conservan los registros de `/data/bb_probe/` y tus otros plugins.

¿Necesitas un informe para compartir? Guárdalo antes de limpiar.

Después de desactivar o activar VCFG, cierra el juego por completo y vuelve a iniciarlo. La aplicación muestra un aviso rojo **VCFG IS TURNED OFF** hasta que pulses cruz (**INSTALL**) en **04 PLUGIN**.

## Para desarrolladores

Estos documentos solo están en inglés.

- [Guía para desarrolladores](../DEVELOPMENT.md): cómo funciona VCFG, estructura del código, compilación, instalación y pruebas.
- [Cómo contribuir](../CONTRIBUTING.md) y [hoja de ruta](../ROADMAP.md).
- [Política de seguridad](../../SECURITY.md): cómo informar de un problema de seguridad.

## Aviso legal

VCFG es un proyecto independiente hecho por afición. No está afiliado a Sony Interactive Entertainment ni a ninguna editora de juegos, ni cuenta con su aprobación o patrocinio.

«PS4» es una marca de su propietario. Aquí se usa solo para indicar en qué hardware funciona el código.
Todos los títulos de juegos y las marcas pertenecen a sus propietarios. Los juegos se identifican por su Title ID. No se incluye código ni recursos de ningún juego.
