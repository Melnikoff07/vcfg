[English](CHANGELOG.en.md)

# VCFG 2.37-beta21

**Beta. Expérimental.** Cette bêta active en même temps de nouvelles fonctions de mémoire et de fluidité pour tous les jeux, afin de voir lesquelles aident vraiment.

## Important : ne désactivez pas FG si un jeu plante

Si un jeu plante ou se fige avec cette bêta, **relancez simplement le jeu. Ne désactivez pas FG dans le menu.**

- Au prochain lancement, VCFG désactive tout seul les expériences de la bêta pour ce jeu, et FG continue de fonctionner comme dans la 2.37.
- Le journal affiche `BETA EXPERIMENTS OFF after crash #1` dans `probe.log`. Les expériences restent désactivées pour ce jeu jusqu'à la prochaine version de VCFG.
- Un gel est compté quand le jeu n'a affiché aucune nouvelle image pendant 10 secondes avant que vous le fermiez. Un jeu qui s'arrête dans ses premières secondes est compté au deuxième lancement de ce type d'affilée : quitter une seule fois à l'écran-titre ne désactive donc rien.
- Si vous désactivez FG à la main, nous perdons le rapport qui nous dit quelle expérience a cassé le jeu. Envoyez plutôt un rapport de bug (onglet **04 PLUGIN**, voir le README).

## Mémoire (surtout PS4 Pro en 1440p / 4K)
- Quand un jeu laisse trop peu de mémoire vidéo, les images générées peuvent utiliser une taille plus petite (1080p, 900p ou 720p) au lieu que FG s'arrête avec "NO DISPLAY MEM".
- Une seule image générée en 1080p comme solution de repli en sortie 1440p et 4K.
- FG peut prendre de la mémoire dans le pool système quand le pool du jeu est plein.
- Une libération de mémoire plus sûre quand le jeu a besoin de récupérer sa mémoire.
- Certains réglages mémoire (early_first, gf_ladder, borrow, acq_probe, load_pause) sont indiqués "on" dans le journal mais ne sont pas encore actifs. Ils arrivent dans la prochaine bêta.

## Fluidité et image
- Moins d'images en retard quand le GPU est occupé (post_budget, late_tail).
- Moins d'images générées cassées lors des fondus et des gros changements de luminosité (fade_hi).
- Un moniteur de cadence, et un conseil "NO GPU HEADROOM" dans l'Advisor du launcher (CUSA02299).
- Flips synchronisés avec le GPU pour CUSA06381.
- CUSA01967 : comportement plus sûr quand la mémoire est épuisée.

## Compteur de FPS seul
- Nouvelle option du launcher "With FG off: overlay only" : le compteur de FPS avec FG désactivé, sans toucher à la mémoire d'affichage du jeu. Utile pour les jeux où FG plante ou abîme l'image. Cette option nécessite le PKG bêta.

## Testé
- PS4 Pro, Beyond: Two Souls en jeu : FG actif pendant toute la session, de 30 à 60 fps dans les scènes légères, de 20 à 40 dans les scènes lourdes, aucun plantage.
- PS4 Slim de base et PS4 Pro : l'autoréparation après un plantage, un gel et deux sorties précoces.

## Problèmes connus
- Les jeux 4K sur PS4 Pro sans mémoire vidéo libre (CUSA14835, CUSA07823, CUSA08308, CUSA23978) tournent toujours sans FG.
- Les plantages par manque de mémoire dans certains jeux Unity, RDR2 et Ghost of Tsushima ne sont pas corrigés dans cette bêta.
- Gardez un seul plugin VCFG. Ne le combinez pas avec d'autres plugins de fréquence d'images ou de mise à l'échelle.

## Installation
- **Mise à jour automatique :** ouvrez le launcher VCFG et acceptez "BETA PLUGIN UPDATE AVAILABLE" (CROSS). Puis redémarrez complètement le jeu.
- **Revenir à la 2.37 :** onglet **06 BETA** du launcher, CIRCLE (restaurer la version précédente).
