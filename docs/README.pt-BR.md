# Streaming Top Series BR (português)

Job serverless que roda toda manhã e mantém listas públicas no **MDBList** com as novidades da
**Netflix**, da **HBO Max**, do **Prime Video** e do **Apple TV** no Brasil. As notas vêm do
**IMDb**, com o TMDB como alternativa:

- **Séries:** uma lista única, a [**StreammySeries**](https://mdblist.com/lists/mestreyodarossi/streammyseries),
  com até 20 séries bem avaliadas por serviço.
- **Filmes:** uma lista única, a [**StreammyMovies**](https://mdblist.com/lists/mestreyodarossi/streammymovies),
  com até 20 lançamentos recentes por serviço. Os critérios são nota ≥ 5,0, sem filmes sem nota
  e sem comédia.

As listas podem ser usadas no Stremio, no Kodi, no Plex e em outras integrações.

## Como funciona

1. O **EventBridge Scheduler** dispara a Lambda às 06:00 para as séries e às 06:15 para os filmes
   (horário de Brasília).
2. A Lambda consulta o **TMDB**, cujos dados de disponibilidade vêm do JustWatch. Ela busca séries
   do catálogo por assinatura de cada serviço com episódio exibido nos últimos 14 dias. Se não
   houver 20 séries elegíveis, a janela é ampliada (21, 30, 45… até 365 dias) até completar 20.
   Para o Apple TV, a seleção de filmes e séries usa as datas de chegada à assinatura no
   JustWatch. A consulta percorre o catálogo completo, incluindo títulos licenciados.
   Se um ano de lançamentos não bastar para completar os 20 filmes, a busca chega a dois anos.
3. Aplica os critérios:
   - nota IMDb ≥ 6,0, com a do TMDB como fallback, excluindo séries sem nota;
   - sem reality shows;
   - sem as franquias Chicago, Law & Order / Lei & Ordem e NCIS.
4. Ordena as séries pela data do episódio mais recente ou pela data de chegada ao Apple TV.
   A nota desempata, e entram até 20 títulos por serviço.
5. Sincroniza os títulos sem duplicatas no MDBList e embaralha a ordem a cada dia. Reexecuções
   no mesmo dia preservam a ordem quando a seleção é a mesma.
6. Grava um snapshot diário em JSON no **S3**, como trilha de auditoria.

## Recomendados

O job `recommendations` (06:30) mantém a lista `Recomendados` com duas fontes: as linhas “Porque
você assistiu” e até 50 sugestões de terror ou ficção científica. As sugestões são filmes
relacionados aos títulos das listas [horror](https://mdblist.com/lists/mestreyodarossi/horror) e
[science-fiction](https://mdblist.com/lists/mestreyodarossi/science-fiction). Ficam de fora os
filmes que já estão nessas listas, os já assistidos e os anteriores a 2016. Também é preciso ter
mais de 50 minutos e nota IMDb a partir de 5,5, com pelo menos 1.000 votos.

As sugestões são renovadas a cada sete dias. Cada renovação troca no máximo 25 títulos, os que
estão há mais tempo na lista, e dá preferência a filmes nunca sugeridos. Entre as
renovações, o job diário reutiliza o conjunto salvo em `data/genre-picks.json` e retira o que foi
assistido ou incluído em uma das listas. A ordem é embaralhada todos os dias.

## Reviews

Com o `TRAKT_CLIENT_ID` configurado no servidor, o Streammy consulta os 40 comentários mais
curtidos de cada título no Trakt. A tela de detalhes exibe até dez deles e complementa a
seleção com o TMDB, até o limite de 12 reviews. Quando uma fonte não retorna textos
aproveitáveis, o Streammy usa as críticas dessa fonte disponíveis no MDBList. A seleção
descarta textos repetidos, spoilers sinalizados e comentários com menos de 15 palavras.

## Destaques de engenharia

- **Arquitetura hexagonal:**
  - o domínio é puro, sem I/O;
  - os casos de uso dependem de portas;
  - os adaptadores são substituíveis.
- **Fail-safe:** se a fonte de dados degradar, nenhuma série é removida. Uma falha em um
  provedor não afeta os outros.
- **Zero dependências em runtime:** o pacote da Lambda é só o código-fonte.
- **Segurança:**
  - as chaves do TMDB e do MDBList ficam no SSM Parameter Store.
  - o identificador do aplicativo Trakt fica no estado criptografado do Terraform.
  - IAM com menor privilégio;
  - CI/CD via GitHub OIDC, sem chaves AWS de longa duração.
- **Observabilidade:**
  - logs JSON estruturados;
  - alarmes de erro e de execução não realizada (*dead man's switch*);
  - DLQ.
- **Qualidade:**
  - ruff e mypy no modo estrito;
  - testes automatizados com relatório de cobertura;
  - `terraform validate` no CI.

Os detalhes de instalação, configuração e deploy estão no [README principal](../README.md) e no
[runbook](runbook.md).
