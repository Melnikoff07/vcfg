<!-- Banner: uncomment when docs/img/banner.png is added (see docs/img/README.md).
<p align="center"><img src="../img/banner.png" alt="VCFG" width="800"></p>
-->

<h1 align="center">VCFG</h1>

<p align="center"><b>Geração de quadros para jogos de PS4: de 30 fps para 60, como plugin do GoldHEN.</b></p>

<div align="center">

[English](../../README.md) ·
[简体中文](README.zh-CN.md) ·
[हिन्दी](README.hi.md) ·
[Español](README.es.md) ·
[العربية](README.ar.md) ·
[Français](README.fr.md) ·
[বাংলা](README.bn.md) ·
**Português (Brasil)** ·
[Русский](../../README_RU.md) ·
[Bahasa Indonesia](README.id.md)

</div>

<div align="center">

[![Última versão](https://img.shields.io/github/v/release/Melnikoff07/vcfg)](https://github.com/Melnikoff07/vcfg/releases/latest)
[![Licença: MIT](https://img.shields.io/github/license/Melnikoff07/vcfg)](../../LICENSE)
[![Discord](https://img.shields.io/badge/Discord-join-5865F2?logo=discord&logoColor=white)](https://discord.gg/ARjeXpZAk)
[![Beta](https://img.shields.io/badge/beta-on%20Discord-orange?logo=discord&logoColor=white)](https://discord.gg/ARjeXpZAk)
[![Downloads](https://img.shields.io/github/downloads/Melnikoff07/vcfg/total)](https://github.com/Melnikoff07/vcfg/releases)

</div>

<!-- Sponsor buttons: uncomment when GitHub Sponsors and Buy Me a Coffee are set up; replace <handle>.
<p align="center">
  <a href="https://github.com/sponsors/Melnikoff07"><img src="https://img.shields.io/badge/Sponsor-GitHub-ea4aaa?logo=githubsponsors&logoColor=white" alt="Sponsor on GitHub"></a>
  <a href="https://buymeacoffee.com/<handle>"><img src="https://img.shields.io/badge/Buy%20me%20a%20coffee-FFDD00?logo=buymeacoffee&logoColor=black" alt="Buy me a coffee"></a>
</p>
-->

> [!WARNING]
> O VCFG é gratuito. Não existe site oficial nem versão paga. Não pague a ninguém por ele.
> O VCFG é experimental. Use por sua conta e risco. Recomendamos jogar offline e no modo para um jogador.

<!-- FG off / FG on grid: uncomment when docs/img/compare-1..4.jpg are added (see docs/img/README.md).
<table align="center">
  <tr>
    <td align="center"><img src="../img/compare-1.jpg" width="400" alt="FG desligada e FG ligada, exemplo 1"><br><sub>CUSAxxxxx — FG desligada / FG ligada</sub></td>
    <td align="center"><img src="../img/compare-2.jpg" width="400" alt="FG desligada e FG ligada, exemplo 2"><br><sub>CUSAxxxxx — FG desligada / FG ligada</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="../img/compare-3.jpg" width="400" alt="FG desligada e FG ligada, exemplo 3"><br><sub>CUSAxxxxx — FG desligada / FG ligada</sub></td>
    <td align="center"><img src="../img/compare-4.jpg" width="400" alt="FG desligada e FG ligada, exemplo 4"><br><sub>CUSAxxxxx — FG desligada / FG ligada</sub></td>
  </tr>
</table>
-->

Esta é uma tradução. A versão de referência é o [README em inglês](../../README.md). Correções são bem-vindas.

**Versão atual: [v2.37](https://github.com/Melnikoff07/vcfg/releases/tag/v2.37).** Para instalar ou atualizar, leia as notas da versão que você vai instalar.

## O que o VCFG faz

O VCFG adiciona quadros gerados aos jogos de PS4. Um jogo a 30 fps é exibido a 60 Hz.

Ele é um plugin do GoldHEN com um aplicativo. O aplicativo instala o plugin e o configura para cada jogo.
Você pode ligar ou desligar a geração de quadros (FG) em cada jogo.

O VCFG é experimental. Alguns jogos rodam bem, outros mostram artefatos e outros travam e fecham.

## Requisitos

- Um console PS4: Base (Phat), Slim ou Pro.
- GoldHEN no console, com os plugins ativados (**GoldHEN → Settings → Plugins**).
- Um jeito de instalar PKG: o GoldHEN Package Installer.

## Instalação

1. Baixe o `VCFG_vX.pkg` em [Releases](https://github.com/Melnikoff07/vcfg/releases). Instale com o GoldHEN Package Installer, por exemplo a partir de `/data/pkg`.
2. Ative **GoldHEN → Settings → Plugins**.
3. Abra o **VCFG** na tela inicial. Ao abrir, o aplicativo:
   - copia os plugins para `/data/GoldHEN/plugins/`;
   - faz backup do `plugins.ini`;
   - adiciona os jogos compatíveis ao `plugins.ini`. Seus outros plugins são mantidos.
4. Escolha um jogo no aplicativo:
   - xis liga ou desliga a FG;
   - triângulo abre as configurações do jogo;
   - quadrado inicia o jogo.
5. Inicie o jogo e espere cerca de 20 segundos. Depois segure **L3+R3 por 3 segundos** para abrir o menu dentro do jogo.

Os jogos marcados como **EXPERIMENTAL** ficam desligados até você ligá-los.

Você pode mudar os botões do menu no aplicativo: aba **03 OVERLAY**, **Menu hotkey**. A mudança vale a partir da próxima vez que o jogo for iniciado.

Para remover o VCFG, veja [Desligar ou remover o VCFG](#desligar-ou-remover-o-vcfg).

### O que o menu mostra

- As opções que não funcionam com as suas outras configurações ficam ocultas, no menu e no aplicativo. Por exemplo, **Below 30 FPS** precisa de Quality ou Sharp.
- Algumas opções mostram o que estão fazendo naquele momento: **ACTIVE**, **READY**, **INERT** ou **LIMITED**. O cabeçalho mostra o motivo da linha selecionada.
- O `probe.log` recebe uma linha `options effective:` no início, a cada mudança e quando um estado muda.

## Novidades da v2.37

- **Dois motores.** O motor novo fica ao lado do CLASSIC, o da 2.36. `FG PATH` no aplicativo escolhe AUTO, NEW ou CLASSIC para cada jogo.
- **Force FG** mantém a geração ligada em jogos nativos a 60 FPS: o jogo roda a 30 e a FG faz 60.
- **Recuperação após falhas por falta de memória.** A próxima inicialização usa um modo de memória mais leve.
- **Atualização dos plugins pelo aplicativo.** Eles só são instalados depois que você confirma. Dá para voltar à versão anterior.

Para atualizar, instale o **VCFG_v2.37.pkg** pela [página da versão](https://github.com/Melnikoff07/vcfg/releases/tag/v2.37), abra o VCFG na tela inicial e depois feche o jogo por completo e abra de novo.
Deixe só um plugin do VCFG ativo.

A FG fica desligada em **CUSA10237** e **CUSA19035**. No momento eles não são compatíveis.

A lista completa de mudanças e limitações está nas notas da versão. Versões anteriores: [CHANGELOG.md](../../CHANGELOG.md) (em inglês).

## Meu jogo funciona?

Veja a [tabela de compatibilidade](../COMPATIBILITY_PLAYERS.md) (em inglês). Ela mostra o status e o FPS de cada jogo testado.
O [relatório completo de compatibilidade](../COMPATIBILITY.md) (em inglês) traz os detalhes e os problemas conhecidos.

O resultado depende do CUSA ID, da atualização do jogo, do modelo do console e do modo de saída.

Seu jogo não está na lista? Teste e conte para a gente no Discord ou pelo [formulário de relato de jogo](https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml).

## Teste a versão beta

As betas saem primeiro no [Discord](https://discord.gg/ARjeXpZAk). Entre para receber versões antecipadas e conversar com os testadores.

Conte o seu resultado pelo [formulário de relato de jogo](https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml):
nome do jogo ou CUSA ID, console, FPS antes e depois, e qualquer problema.

## Ajuda e comunidade

Tire dúvidas e compartilhe seus testes no [Discord](https://discord.gg/ARjeXpZAk).

## Relatar um bug

1. No aplicativo, abra a aba **04 PLUGIN** e aperte triângulo (**DEBUG LOG**) para ligar o log de depuração.
2. Inicie o jogo e faça o problema acontecer de novo.
3. Volte ao aplicativo e aperte círculo (**REPORT**) para salvar um relatório. Se o aplicativo mostrar um ID de relatório (`ID: #...`), anote. Anote também o **VCFG ID** que aparece no cabeçalho do aplicativo.
4. Abra o [formulário de bug](https://github.com/Melnikoff07/vcfg/issues/new?template=bug.yml) e anexe o `vcfg_report.txt`. Ele está no seu pendrive ou em `/data/vcfg_report.txt` por FTP. Se puder, anexe também o `/data/bb_probe/probe.log`.

> [!IMPORTANT]
> Não publique PSN ID, nomes de conta nem endereços IP nas issues.

O que o relatório contém:

- a versão do aplicativo, a do firmware e as dos jogos;
- o `plugins.ini`, as suas configurações e a lista de arquivos do plugin;
- um resumo automático de cada jogo;
- os logs do plugin das duas últimas vezes que um jogo foi iniciado.

Uma pequena "caixa-preta" fica sempre ligada. Ela salva as primeiras e as últimas 80 linhas do log de cada início de jogo em `/data/bb_probe/trace-<TITLE>.txt`.
Assim, o relatório mostra onde o início do jogo parou, mesmo com o log de depuração desligado.

## Perguntas frequentes e solução de problemas

### O jogo fecha ao iniciar

Desligue o VCFG nesse jogo: selecione o jogo no aplicativo e aperte xis para desligar a FG. Depois inicie o jogo de novo.

Se ele continuar fechando com a FG desligada, a causa pode ser outro plugin ou patch. Deixe só um plugin do VCFG ativo.

Mantenha o VCFG desligado em **CUSA10237** e **CUSA19035**. No momento eles não são compatíveis.

### O menu dentro do jogo não abre

Espere cerca de 20 segundos depois que o jogo iniciar. Depois segure **L3+R3 por 3 segundos**.

Se você mudou o **Menu hotkey** no aplicativo (aba **03 OVERLAY**), use os seus botões. A mudança vale a partir da próxima vez que o jogo for iniciado.

### O aplicativo mostra "NEEDS UPDATE"

O plugin no console é mais antigo que o aplicativo. O aplicativo instala e atualiza o plugin ao abrir.

Para fazer isso de novo, aperte xis (**INSTALL**) em **04 PLUGIN**. Depois feche o jogo por completo e abra de novo.

### Onde ficam os logs?

- Relatório: `/data/vcfg_report.txt`, ou o seu pendrive.
- Log do plugin: `/data/bb_probe/probe.log`.
- Caixa-preta: `/data/bb_probe/trace-<TITLE>.txt`.

Esses logs continuam no console quando você desliga ou apaga o VCFG pelo aplicativo.

### Um jogo a 30 fps vai rodar a 60 estáveis?

O VCFG dobra a taxa de quadros do jogo. Você só tem 60 estáveis se o jogo mantiver 30 estáveis.
Se o jogo cair para 25, você vê cerca de 50. O VCFG não adiciona um número variável de quadros para completar 60.

### Funciona com patches de 60 fps?

Por padrão, não: quando um jogo já roda a 60 fps, o VCFG normalmente não gera quadros.
Para usar a FG mesmo assim, ligue **Force FG** no menu dentro do jogo. O jogo passa a ser limitado a 30 fps e a FG gera até 60. As verificações de segurança ainda podem desligar a FG.

### Eu só quero o contador de FPS

Ainda não existe um modo só com o contador de FPS. Ele está na nossa lista.

Quando você desliga a FG de um jogo no aplicativo, o VCFG não é carregado nesse jogo, então o overlay também não aparece.
Em um jogo que funciona com o VCFG, você pode desligar a FG no menu dentro do jogo (**L3+R3**) e manter o overlay ligado.

Para um contador de FPS simples, sem geração de quadros, use o do GoldHEN 2.3 ou mais recente: **Settings → ★ GoldHEN ★ → Game Overlay**. Ele funciona sem o VCFG.

### Vejo borrões em volta de objetos rápidos

Um pouco de borrão nas bordas de movimentos rápidos é uma limitação conhecida dos quadros gerados.

Tente outro modo: Quality, Fast ou Sharp. Se continuar ruim, envie um [relatório](#relatar-um-bug) e um vídeo curto.

### O overlay diz que a FG está ligada, mas o jogo não parece mais fluido

Em alguns jogos a geração para depois de uma cutscene ou de um carregamento, por exemplo quando o jogo envia mais trabalho por quadro do que o VCFG consegue processar.

Envie o `probe.log` dessa sessão. O log mostra por que a FG parou.

### O aplicativo mantém o VCFG desligado no meu jogo

Alguns jogos ocupam toda a memória de vídeo antes de o VCFG carregar. Nesse caso a geração de quadros não consegue começar, e o aplicativo mantém o VCFG desligado para proteger o jogo.

Na [tabela de compatibilidade](../COMPATIBILITY_PLAYERS.md) (em inglês), esses jogos têm a nota "FG off (low memory)".

## Desligar ou remover o VCFG

No aplicativo, abra a aba **04 PLUGIN**. Aperte quadrado (**TURN OFF**) ou aperte R2 duas vezes (**WIPE ALL**).

Os dois botões removem:

- os arquivos do plugin VCFG;
- as entradas do VCFG no `plugins.ini` e os backups desse arquivo;
- as configurações, os dados de adaptação e os perfis do VCFG.

Os dois botões mantêm os logs em `/data/bb_probe/` e os seus outros plugins.

Precisa de um relatório para compartilhar? Salve antes de limpar.

Depois de desligar ou ligar o VCFG, feche o jogo por completo e abra de novo. O aplicativo mostra uma faixa vermelha **VCFG IS TURNED OFF** até você apertar xis (**INSTALL**) em **04 PLUGIN**.

## Para desenvolvedores

Estes documentos existem só em inglês.

- [Guia do desenvolvedor](../DEVELOPMENT.md): como o VCFG funciona, organização do código, compilação, instalação e testes.
- [Como contribuir](../CONTRIBUTING.md) e [planos do projeto](../ROADMAP.md).
- [Política de segurança](../../SECURITY.md): como relatar um problema de segurança.

## Aviso legal

O VCFG é um projeto independente, feito por hobby. Ele não é afiliado à Sony Interactive Entertainment nem a nenhuma editora de jogos, e não tem aprovação nem patrocínio delas.

"PS4" é uma marca do seu proprietário. Ela é usada aqui só para dizer em qual hardware o código roda.
Todos os títulos de jogos e marcas pertencem aos seus donos. Os jogos são identificados pelo Title ID. Nenhum código ou conteúdo de jogo está incluído.
