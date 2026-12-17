<!-- Banner: uncomment when docs/img/banner.png is added (see docs/img/README.md).
<p align="center"><img src="../img/banner.png" alt="VCFG" width="800"></p>
-->

<h1 align="center">VCFG</h1>

<p align="center"><b>Génération d'images pour les jeux PS4 : de 30 fps à 60, sous forme de plugin GoldHEN.</b></p>

<div align="center">

[English](../../README.md) ·
[简体中文](README.zh-CN.md) ·
[हिन्दी](README.hi.md) ·
[Español](README.es.md) ·
[العربية](README.ar.md) ·
**Français** ·
[বাংলা](README.bn.md) ·
[Português (Brasil)](README.pt-BR.md) ·
[Русский](../../README_RU.md) ·
[Bahasa Indonesia](README.id.md)

</div>

<div align="center">

[![Dernière version](https://img.shields.io/github/v/release/Melnikoff07/vcfg)](https://github.com/Melnikoff07/vcfg/releases/latest)
[![Licence : MIT](https://img.shields.io/github/license/Melnikoff07/vcfg)](../../LICENSE)
[![Discord](https://img.shields.io/badge/Discord-join-5865F2?logo=discord&logoColor=white)](https://discord.gg/ARjeXpZAk)
[![Beta](https://img.shields.io/badge/beta-on%20Discord-orange?logo=discord&logoColor=white)](https://discord.gg/ARjeXpZAk)
[![Téléchargements](https://img.shields.io/github/downloads/Melnikoff07/vcfg/total)](https://github.com/Melnikoff07/vcfg/releases)

</div>

<!-- Sponsor buttons: uncomment when GitHub Sponsors and Buy Me a Coffee are set up; replace <handle>.
<p align="center">
  <a href="https://github.com/sponsors/Melnikoff07"><img src="https://img.shields.io/badge/Sponsor-GitHub-ea4aaa?logo=githubsponsors&logoColor=white" alt="Sponsor on GitHub"></a>
  <a href="https://buymeacoffee.com/<handle>"><img src="https://img.shields.io/badge/Buy%20me%20a%20coffee-FFDD00?logo=buymeacoffee&logoColor=black" alt="Buy me a coffee"></a>
</p>
-->

> [!WARNING]
> VCFG est gratuit. Il n'existe ni site officiel ni version payante. Ne payez personne pour l'obtenir.
> VCFG est expérimental. Utilisez-le à vos risques et périls. Il est recommandé de jouer hors ligne et en solo.

<!-- FG off / FG on grid: uncomment when docs/img/compare-1..4.jpg are added (see docs/img/README.md).
<table align="center">
  <tr>
    <td align="center"><img src="../img/compare-1.jpg" width="400" alt="FG désactivée et FG activée, exemple 1"><br><sub>CUSAxxxxx — FG désactivée / FG activée</sub></td>
    <td align="center"><img src="../img/compare-2.jpg" width="400" alt="FG désactivée et FG activée, exemple 2"><br><sub>CUSAxxxxx — FG désactivée / FG activée</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="../img/compare-3.jpg" width="400" alt="FG désactivée et FG activée, exemple 3"><br><sub>CUSAxxxxx — FG désactivée / FG activée</sub></td>
    <td align="center"><img src="../img/compare-4.jpg" width="400" alt="FG désactivée et FG activée, exemple 4"><br><sub>CUSAxxxxx — FG désactivée / FG activée</sub></td>
  </tr>
</table>
-->

Ceci est une traduction. La version de référence est le [README en anglais](../../README.md). Les corrections sont les bienvenues.

**Version actuelle : [v2.37](https://github.com/Melnikoff07/vcfg/releases/tag/v2.37).** Pour l'installation et la mise à jour, lisez les notes de la version que vous installez.

## À quoi sert VCFG

VCFG ajoute des images générées aux jeux PS4. Un jeu à 30 fps s'affiche à 60 Hz.

C'est un plugin GoldHEN accompagné d'une application. L'application installe le plugin et le configure pour chaque jeu.
Vous pouvez activer ou désactiver la génération d'images (FG) pour chaque jeu.

VCFG est expérimental. Certains jeux tournent bien, d'autres affichent des artefacts et d'autres plantent.

## Configuration requise

- Une console PS4 : Base (Phat), Slim ou Pro.
- GoldHEN sur la console, avec les plugins activés (**GoldHEN → Settings → Plugins**).
- De quoi installer un PKG : le GoldHEN Package Installer.

## Installation

1. Téléchargez `VCFG_vX.pkg` depuis [Releases](https://github.com/Melnikoff07/vcfg/releases). Installez-le avec le GoldHEN Package Installer, par exemple depuis `/data/pkg`.
2. Activez **GoldHEN → Settings → Plugins**.
3. Lancez **VCFG** depuis l'écran d'accueil. Au démarrage, l'application :
   - copie les plugins dans `/data/GoldHEN/plugins/` ;
   - sauvegarde `plugins.ini` ;
   - ajoute les jeux pris en charge à `plugins.ini`. Vos autres plugins sont conservés.
4. Choisissez un jeu dans l'application :
   - croix active ou désactive la FG ;
   - triangle ouvre les réglages du jeu ;
   - carré lance le jeu.
5. Lancez le jeu et attendez environ 20 secondes. Maintenez ensuite **L3+R3 pendant 3 secondes** pour ouvrir le menu en jeu.

Les jeux marqués **EXPERIMENTAL** restent désactivés tant que vous ne les activez pas.

Vous pouvez changer les touches du menu dans l'application : onglet **03 OVERLAY**, **Menu hotkey**. Le changement prend effet au prochain lancement du jeu.

Pour retirer VCFG, voir [Désactiver ou supprimer VCFG](#désactiver-ou-supprimer-vcfg).

### Ce que le menu affiche

- Les options qui ne peuvent pas fonctionner avec vos autres réglages sont masquées, dans le menu comme dans l'application. Par exemple, **Below 30 FPS** nécessite Quality ou Sharp.
- Certaines options indiquent ce qu'elles font à cet instant : **ACTIVE**, **READY**, **INERT** ou **LIMITED**. L'en-tête donne la raison pour la ligne sélectionnée.
- Une ligne `options effective:` est écrite dans `probe.log` au démarrage, à chaque modification et quand un état change.

## Nouveautés de la v2.37

- **Deux moteurs.** Le nouveau moteur cohabite avec CLASSIC, celui de la 2.36. `FG PATH` dans l'application choisit AUTO, NEW ou CLASSIC pour chaque jeu.
- **Force FG** garde la génération active dans les jeux nativement à 60 FPS : le jeu tourne à 30 et la FG affiche 60.
- **Reprise après un plantage par manque de mémoire.** Le lancement suivant utilise un mode mémoire plus léger.
- **Mise à jour des plugins depuis l'application.** Rien n'est installé sans votre confirmation. Vous pouvez revenir à la version précédente.

Pour mettre à jour, installez **VCFG_v2.37.pkg** depuis [la page de la version](https://github.com/Melnikoff07/vcfg/releases/tag/v2.37), lancez VCFG depuis l'écran d'accueil, puis fermez complètement le jeu et relancez-le.
Ne gardez qu'un seul plugin VCFG actif.

La FG reste désactivée pour **CUSA10237** et **CUSA19035**. Ils ne sont pas pris en charge pour le moment.

La liste complète des changements et des limites se trouve dans les notes de version. Versions plus anciennes : [CHANGELOG.md](../../CHANGELOG.md) (en anglais).

## Mon jeu fonctionne-t-il ?

Consultez le [tableau de compatibilité](../COMPATIBILITY_PLAYERS.md) (en anglais). Il indique l'état et les FPS de chaque jeu testé.
Le [rapport de compatibilité complet](../COMPATIBILITY.md) (en anglais) donne les détails et les problèmes connus.

Le résultat dépend du CUSA ID, de la mise à jour du jeu, du modèle de console et du mode de sortie.

Votre jeu n'est pas dans la liste ? Testez-le et dites-le-nous sur Discord ou avec le [formulaire de rapport de jeu](https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml).

## Essayer la bêta

Les bêtas sont publiées d'abord sur [Discord](https://discord.gg/ARjeXpZAk). Rejoignez-nous pour obtenir les versions en avance et discuter avec les testeurs.

Partagez votre résultat avec le [formulaire de rapport de jeu](https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml) :
nom du jeu ou CUSA ID, console, FPS avant et après, et problèmes éventuels.

## Aide et communauté

Posez vos questions et partagez vos tests sur [Discord](https://discord.gg/ARjeXpZAk).

## Signaler un bug

1. Dans l'application, ouvrez l'onglet **04 PLUGIN** et appuyez sur triangle (**DEBUG LOG**) pour activer le journal de débogage.
2. Lancez le jeu et reproduisez le problème.
3. Revenez dans l'application et appuyez sur rond (**REPORT**) pour enregistrer un rapport. Si l'application affiche un identifiant de rapport (`ID: #...`), notez-le. Notez aussi le **VCFG ID** affiché dans l'en-tête de l'application.
4. Ouvrez le [formulaire de signalement de bug](https://github.com/Melnikoff07/vcfg/issues/new?template=bug.yml) et joignez `vcfg_report.txt`. Il se trouve sur votre clé USB, ou dans `/data/vcfg_report.txt` par FTP. Si possible, joignez aussi `/data/bb_probe/probe.log`.

> [!IMPORTANT]
> Ne publiez ni PSN ID, ni nom de compte, ni adresse IP dans les issues.

Ce que contient le rapport :

- la version de l'application, celle du firmware et celles des jeux ;
- `plugins.ini`, vos réglages et la liste des fichiers du plugin ;
- un résumé automatique pour chaque jeu ;
- les journaux du plugin des deux derniers lancements de jeu.

Une petite « boîte noire » est toujours active. Elle enregistre les 80 premières et les 80 dernières lignes du journal de chaque lancement de jeu dans `/data/bb_probe/trace-<TITLE>.txt`.
Le rapport montre donc où le lancement d'un jeu s'est arrêté, même si le journal de débogage était désactivé.

## FAQ et dépannage

### Le jeu plante au démarrage

Désactivez VCFG pour ce jeu : sélectionnez-le dans l'application et appuyez sur croix pour désactiver la FG. Relancez ensuite le jeu.

S'il plante encore avec la FG désactivée, la cause peut être un autre plugin ou un patch. Ne gardez qu'un seul plugin VCFG actif.

Laissez VCFG désactivé pour **CUSA10237** et **CUSA19035**. Ils ne sont pas pris en charge pour le moment.

### Le menu en jeu ne s'ouvre pas

Attendez environ 20 secondes après le lancement du jeu. Maintenez ensuite **L3+R3 pendant 3 secondes**.

Si vous avez changé **Menu hotkey** dans l'application (onglet **03 OVERLAY**), utilisez vos propres touches. Le changement prend effet au prochain lancement du jeu.

### L'application affiche « NEEDS UPDATE »

Le plugin présent sur la console est plus ancien que l'application. L'application installe et met à jour le plugin à son démarrage.

Pour recommencer, appuyez sur croix (**INSTALL**) dans **04 PLUGIN**. Fermez ensuite complètement le jeu et relancez-le.

### Où sont les journaux ?

- Rapport : `/data/vcfg_report.txt`, ou votre clé USB.
- Journal du plugin : `/data/bb_probe/probe.log`.
- Boîte noire : `/data/bb_probe/trace-<TITLE>.txt`.

Ces journaux restent sur la console quand vous désactivez ou effacez VCFG dans l'application.

### Un jeu à 30 fps tournera-t-il à 60 stables ?

VCFG double la fréquence d'images du jeu. Vous n'aurez 60 stables que si le jeu tient 30 stables.
Si le jeu tombe à 25, vous verrez environ 50. VCFG n'ajoute pas un nombre variable d'images pour compléter jusqu'à 60.

### Est-ce compatible avec les patchs 60 fps ?

Pas par défaut : quand un jeu tourne déjà à 60 fps, VCFG ne génère normalement pas d'images.
Pour utiliser la FG malgré tout, activez **Force FG** dans le menu en jeu. Le jeu est alors limité à 30 fps et la FG génère jusqu'à 60. Les contrôles de sécurité peuvent encore désactiver la FG.

### Je veux seulement le compteur de FPS

Il n'y a pas encore de mode « compteur de FPS seul ». C'est sur notre liste.

Quand vous désactivez la FG d'un jeu dans l'application, VCFG n'est pas chargé pour ce jeu, donc il n'y a pas d'overlay non plus.
Dans un jeu qui fonctionne avec VCFG, vous pouvez désactiver la FG dans le menu en jeu (**L3+R3**) et garder l'overlay.

Pour un simple compteur de FPS sans génération d'images, utilisez celui de GoldHEN 2.3 ou plus récent : **Settings → ★ GoldHEN ★ → Game Overlay**. Il fonctionne sans VCFG.

### Je vois des traînées autour des objets rapides

De légères traînées au bord des mouvements rapides sont une limite connue des images générées.

Essayez un autre mode : Quality, Fast ou Sharp. Si le résultat reste mauvais, envoyez un [rapport](#signaler-un-bug) et une courte vidéo.

### L'overlay indique que la FG est active, mais le jeu ne paraît pas plus fluide

Dans certains jeux, la génération s'arrête après une cinématique ou un chargement, par exemple quand le jeu envoie plus de travail par image que VCFG ne peut en traiter.

Envoyez le `probe.log` de cette session. Le journal nous dit pourquoi la FG s'est arrêtée.

### L'application garde VCFG désactivé pour mon jeu

Certains jeux occupent toute la mémoire d'affichage avant le chargement de VCFG. La génération ne peut alors pas démarrer, et l'application garde VCFG désactivé pour protéger le jeu.

Dans le [tableau de compatibilité](../COMPATIBILITY_PLAYERS.md) (en anglais), ces jeux portent la note « FG off (low memory) ».

## Désactiver ou supprimer VCFG

Dans l'application, ouvrez l'onglet **04 PLUGIN**. Appuyez sur carré (**TURN OFF**), ou deux fois sur R2 (**WIPE ALL**).

Les deux touches suppriment :

- les fichiers du plugin VCFG ;
- les entrées VCFG dans `plugins.ini` et les sauvegardes de ce fichier ;
- les réglages, les données d'adaptation et les profils de VCFG.

Les deux touches conservent les journaux dans `/data/bb_probe/` et vos autres plugins.

Besoin d'un rapport à partager ? Enregistrez-le avant le nettoyage.

Après avoir désactivé ou activé VCFG, fermez complètement le jeu et relancez-le. L'application affiche une bannière rouge **VCFG IS TURNED OFF** jusqu'à ce que vous appuyiez sur croix (**INSTALL**) dans **04 PLUGIN**.

## Pour les développeurs

Ces documents n'existent qu'en anglais.

- [Guide du développeur](../DEVELOPMENT.md) : fonctionnement de VCFG, organisation du code, compilation, installation et tests.
- [Comment contribuer](../CONTRIBUTING.md) et [feuille de route](../ROADMAP.md).
- [Politique de sécurité](../../SECURITY.md) : comment signaler un problème de sécurité.

## Mentions légales

VCFG est un projet amateur indépendant. Il n'est ni affilié à Sony Interactive Entertainment ou à un éditeur de jeux, ni approuvé ou sponsorisé par eux.

« PS4 » est une marque de son propriétaire. Elle est citée ici uniquement pour indiquer sur quel matériel le code fonctionne.
Tous les titres de jeux et toutes les marques appartiennent à leurs propriétaires. Les jeux sont désignés par leur Title ID. Aucun code ni contenu de jeu n'est inclus.
