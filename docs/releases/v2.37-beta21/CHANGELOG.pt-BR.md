[English](CHANGELOG.en.md)

# VCFG 2.37-beta21

**Beta. Experimental.** Esta beta liga novos recursos de memória e fluidez em todos os jogos de uma vez, para vermos quais realmente ajudam.

## Importante: não desligue o FG se um jogo travar

Se um jogo fechar sozinho ou congelar com esta beta, **apenas reinicie o jogo. Não desligue o FG no menu.**

- Na próxima vez que você abrir, o VCFG desliga sozinho os experimentos da beta para esse jogo, e o FG continua funcionando como na 2.37.
- O log mostra `BETA EXPERIMENTS OFF after crash #1` em `probe.log`. Os experimentos ficam desligados para esse jogo até a próxima versão do VCFG.
- Conta como congelamento quando o jogo ficou 10 segundos sem mostrar nenhum quadro novo antes de você fechá-lo. Um jogo que para nos primeiros segundos só conta na segunda vez seguida, então sair uma única vez na tela de título não desliga nada.
- Se você desligar o FG manualmente, perdemos o relatório que diz qual experimento quebrou o jogo. Envie um relatório de bug (aba **04 PLUGIN**, veja o README).

## Memória (principalmente PS4 Pro em 1440p / 4K)
- Quando um jogo deixa pouca memória de vídeo, os quadros gerados podem usar um tamanho menor (1080p, 900p ou 720p) em vez de o FG parar com "NO DISPLAY MEM".
- Um único quadro gerado em 1080p como alternativa na saída 1440p e 4K.
- O FG pode pegar memória do pool do sistema quando o pool do próprio jogo está cheio.
- Liberação de memória mais segura quando o jogo precisa da memória de volta.
- Alguns botões de memória (early_first, gf_ladder, borrow, acq_probe, load_pause) aparecem como "on" no log, mas ainda não estão ativos. Eles chegam na próxima beta.

## Fluidez e imagem
- Menos quadros atrasados quando a GPU está ocupada (post_budget, late_tail).
- Menos quadros gerados quebrados em fades e grandes mudanças de brilho (fade_hi).
- Um monitor de cadência e uma dica "NO GPU HEADROOM" no Advisor do launcher (CUSA02299).
- Flips sincronizados com a GPU para CUSA06381.
- CUSA01967: comportamento mais seguro quando a memória acaba.

## Somente contador de FPS
- Nova opção do launcher "With FG off: overlay only": o contador de FPS com o FG desligado, sem mexer na memória de vídeo do jogo. Útil para jogos em que o FG trava ou estraga a imagem. Esta opção exige o PKG beta.

## Testado
- PS4 Pro, Beyond: Two Souls em gameplay: FG ligado a sessão toda, de 30 a 60 fps em cenas leves, de 20 a 40 em cenas pesadas, sem travamentos.
- PS4 Slim básico e PS4 Pro: a recuperação automática após um travamento, um congelamento e duas saídas antecipadas.

## Problemas conhecidos
- Jogos de PS4 Pro em 4K sem memória de vídeo livre (CUSA14835, CUSA07823, CUSA08308, CUSA23978) continuam rodando sem FG.
- Travamentos por falta de memória em alguns jogos Unity, RDR2 e Ghost of Tsushima não foram corrigidos nesta beta.
- Mantenha apenas um plugin VCFG. Não combine com outros plugins de taxa de quadros ou de escala.

## Instalação
- **Atualização automática:** abra o launcher do VCFG e aceite "BETA PLUGIN UPDATE AVAILABLE" (CROSS). Depois reinicie o jogo por completo.
- **Voltar para a 2.37:** aba **06 BETA** do launcher, CIRCLE (restaurar a versão anterior).
