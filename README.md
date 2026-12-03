<div align="center">

# SampleCRM

*CRM multi-tenant mínimo que demonstra os data groups do Amazon Aurora PostgreSQL*

[![Aurora PostgreSQL 19.0 em preview](https://img.shields.io/badge/Aurora_PostgreSQL-19.0_preview-527fff?style=flat-square)](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-data-groups.html)
[![AWS CDK v2](https://img.shields.io/badge/AWS_CDK-v2-ff9900?style=flat-square)](https://docs.aws.amazon.com/cdk/v2/guide/home.html)
[![Python 3.15](https://img.shields.io/badge/Python-3.15-3776ab?style=flat-square&logo=python&logoColor=white)](https://www.python.org)
[![Node.js 24](https://img.shields.io/badge/Node.js-24-3c873a?style=flat-square&logo=nodedotjs&logoColor=white)](https://nodejs.org)
[![React 19](https://img.shields.io/badge/React-19-58c4dc?style=flat-square&logo=react&logoColor=white)](https://react.dev)

[Visão geral](#visão-geral) • [Arquitetura](#arquitetura) • [Primeiros passos](#primeiros-passos) • [Roteiro da demonstração](#roteiro-da-demonstração) • [Tarefas do mise](#tarefas-do-mise) • [Ambiente de preview](#particularidades-do-ambiente-de-preview) • [Limitações](#limitações-conhecidas)

</div>

O SampleCRM é um CRM (Customer Relationship Management) multi-tenant mínimo que demonstra os [data groups do Amazon Aurora PostgreSQL](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-data-groups.html), recurso em preview desde 02/12/2026. Cada um dos 3 tenants da demonstração (`acme`, `globex` e `initech`) possui um data group próprio, com uma chave própria do AWS KMS (Key Management Service), um endpoint próprio e um banco de dados com 20 contatos de exemplo. No roteiro deste repositório, o operador da demonstração move o data group do tenant `acme` para outro cluster e restaura somente o data group do tenant `globex`. Durante a movimentação, a API do tenant `acme` fica indisponível por cerca de 10 segundos.

> [!IMPORTANT]
> Os data groups estão disponíveis somente no [ambiente de preview do Amazon RDS](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/working-with-the-apg-database-preview-environment.html) (Relational Database Service), na região `us-east-2`, com o Aurora PostgreSQL 19 Beta 4 (versão de engine `19.0`). O ambiente de preview exclui cada cluster 60 dias depois da criação, junto com os backups e os snapshots desse cluster. A AWS proíbe o uso de versões de preview em produção.

## Visão geral

Um data group é um contêiner de um ou mais bancos de dados dentro de um cluster do Aurora. O Aurora criptografa, monitora, move e restaura cada data group como uma unidade. No Aurora PostgreSQL, cada data group corresponde a um tablespace de mesmo nome, portanto um banco criado nesse tablespace pertence ao data group.

Um [data group endpoint](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-data-groups-endpoints.html) é um par de nomes DNS próprio de um data group, com um nome para escrita e outro para leitura. Depois de uma movimentação, o DNS resolve esses nomes para o cluster de destino, de forma que a aplicação mantém o mesmo endereço de conexão. A demonstração usa somente o nome de escrita.

A tabela abaixo relaciona as cinco capacidades dos data groups exercitadas pela demonstração com as etapas do [roteiro](#roteiro-da-demonstração):

| Capacidade | Demonstração no SampleCRM | Etapas |
| --- | --- | --- |
| Chave do KMS por data group | Cada data group usa uma chave própria (`alias/samplecrm/<tenant>`), mantida na movimentação e na restauração | [2](#2-data-groups-chaves-e-endpoints), [4](#4-movimentação-entre-clusters) e [5](#5-restauração-de-um-único-data-group) |
| Data group endpoint por tenant | O backend conecta-se ao endpoint `samplecrm-<tenant>`, que acompanha o data group na movimentação | [2](#2-data-groups-chaves-e-endpoints) e [4](#4-movimentação-entre-clusters) |
| Monitoramento da carga por data group | Uma carga sobre o banco da Acme eleva somente as métricas do data group `acme` | [3](#3-monitoramento-por-data-group) |
| Movimentação entre clusters | O data group `acme` é movido do cluster `samplecrm-1` para o cluster `samplecrm-2` | [4](#4-movimentação-entre-clusters) |
| Restauração de um único data group | Somente o data group `globex` é restaurado num instante anterior | [5](#5-restauração-de-um-único-data-group) |

## Arquitetura

O diagrama abaixo mostra o caminho de uma requisição até o data group do tenant e os dois caminhos usados pelo operador da demonstração:

```mermaid
flowchart TB
    user(["Usuário de um tenant"])
    operator(["Operador<br/>tarefas do mise"])

    cdn["Amazon CloudFront"]
    site[("Amazon S3<br/>frontend React")]
    cognito["Amazon Cognito<br/>custom:tenant_id"]
    gateway["Amazon API Gateway<br/>API HTTP"]

    subgraph vpc ["VPC com subnets isoladas"]
        api["Lambda do backend<br/>api.py"]
        ops["Lambda de operação<br/>samplecrm-ops"]

        subgraph preview ["Clusters do Aurora PostgreSQL no ambiente de preview do RDS"]
            subgraph c1 ["Cluster samplecrm-1"]
                acme[("Data group acme<br/>chave do KMS própria")]
                globex[("Data group globex<br/>chave do KMS própria")]
                initech[("Data group initech<br/>chave do KMS própria")]
            end
            subgraph c2 ["Cluster samplecrm-2"]
                target["Destino da<br/>movimentação"]
            end
        end
    end

    user --> cdn
    user -. "login gerenciado" .-> cognito
    cdn --> site
    cdn -- "/api/*" --> gateway
    gateway -. "valida o ID token" .-> cognito
    gateway --> api
    api -- "endpoint<br/>samplecrm-acme" --> acme
    api -- "endpoint<br/>samplecrm-globex" --> globex
    api -- "endpoint<br/>samplecrm-initech" --> initech
    acme -. "movimentação" .-> target
    operator -- "métricas e carga" --> ops
    operator -- "API do RDS" --> preview
    ops -- "SQL" --> preview
```

### Aplicação

O frontend ([`frontend/src/App.tsx`](frontend/src/App.tsx)) é uma aplicação React distribuída pelo Amazon CloudFront a partir de um bucket do Amazon S3. A aplicação tem duas telas: o login gerenciado do Amazon Cognito e a lista de contatos do tenant. A lista de contatos é atualizada 2 segundos depois do fim de cada atualização. Quando uma atualização falha, a tela mostra um aviso de indisponibilidade do banco até a próxima atualização bem-sucedida.

O Amazon Cognito autentica os usuários. Cada usuário possui o atributo imutável `custom:tenant_id`, gravado na criação do usuário. O ID token emitido pelo Cognito contém esse atributo.

A API HTTP do Amazon API Gateway valida o ID token e encaminha cada requisição para a função Lambda do backend. O CloudFront publica essa API no mesmo domínio do frontend, sob o caminho `/api/*`.

A função Lambda do backend ([`backend/src/api.py`](backend/src/api.py)) lê o tenant no ID token e conecta-se somente ao banco de dados desse tenant, por meio do data group endpoint do tenant e da role de aplicação `<tenant>_app`. Cada requisição abre uma conexão nova, portanto o backend resolve o endpoint novamente depois de uma movimentação ou de uma troca de endpoint (a transferência de um data group endpoint para outro data group, exercitada na etapa 5 do roteiro). Quando a conexão falha, o backend repete a tentativa a cada segundo por até 10 segundos. Ao fim desse prazo, o backend responde com o status 503.

### Banco de dados

Os dois clusters do Aurora PostgreSQL 19.0 (`samplecrm-1` e `samplecrm-2`) pertencem ao ambiente de preview do RDS. Os data groups exigem o armazenamento Aurora I/O-Optimized, portanto os dois clusters usam esse armazenamento. Cada cluster tem uma instância de escrita da classe `db.serverless`. O cluster `samplecrm-1` contém os três data groups. O cluster `samplecrm-2` serve de destino para a movimentação.

O Aurora associa as roles do PostgreSQL a cada data group por meio de [mapeamentos de role](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-data-groups-users.html). O mapeamento `DATAGROUP_CONSTRAINED` vincula a role a um único data group. Uma role com esse mapeamento conecta-se somente aos bancos do próprio data group e acompanha o data group numa movimentação. O mapeamento `EXPECT_NAME_MATCH` serve para roles usadas em todo o cluster, como o administrador. Numa movimentação, uma role com esse mapeamento precisa existir com o mesmo nome no cluster de destino.

### Provisionamento e operação

A stack `SampleCrm` ([`infra/lib/samplecrm-stack.ts`](infra/lib/samplecrm-stack.ts)) define a infraestrutura da demonstração com o AWS CDK (Cloud Development Kit).

O custom resource do projeto ([`infra/custom-resources/handler.py`](infra/custom-resources/handler.py)) é um código em Python acionado pelo AWS CloudFormation, por meio de funções Lambda, durante o deploy e a remoção da stack. Esse custom resource cria o DB subnet group, os dois clusters, os três data groups e os três usuários da demonstração no Cognito. O CloudFormation não oferece um tipo de recurso para os data groups. Além disso, os tipos de recurso do RDS no CloudFormation atuam somente sobre o ambiente regular do RDS. Por isso o custom resource chama a API do RDS no endpoint `rds-preview.us-east-2.amazonaws.com`.

O provisionador SQL ([`backend/src/provision.py`](backend/src/provision.py)) prepara o banco de cada tenant depois que o data group fica ativo. O provisionador mapeia o administrador `postgres` como `EXPECT_NAME_MATCH` (requisito da movimentação), cria a role `<tenant>_app` e mapeia essa role como `DATAGROUP_CONSTRAINED`. Em seguida, o provisionador cria o banco `crm_<tenant>` no tablespace do data group e cria a tabela de contatos com os 20 contatos de exemplo. Na remoção da stack, o provisionador exclui o banco do tenant, porque o Aurora exclui somente um data group sem bancos de dados.

A função de operação `samplecrm-ops` ([`backend/src/ops.py`](backend/src/ops.py)) executa dentro da VPC (Virtual Private Cloud) as [consultas SQL de monitoramento](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-data-groups-monitoring.html) da documentação dos data groups e o gerador de carga. Os clusters aceitam conexões somente de dentro da VPC, por isso o computador do operador consulta os bancos por meio dessa função. As tarefas `dg:metrics` e `dg:load` do [mise](https://mise.jdx.dev/), o gerenciador de ferramentas e de tarefas do projeto, invocam essa função.

## Pré-requisitos

A demonstração exige os quatro itens abaixo:

- Uma conta da AWS com acesso ao ambiente de preview do RDS
- Um perfil da AWS CLI com permissão de administrador nessa conta
- O [mise](https://mise.jdx.dev/getting-started.html) instalado
- Um shell com bash e `curl` (os testes de 03/12/2026 usaram o macOS)

O mise instala as demais ferramentas nas versões fixadas no [`mise.toml`](mise.toml):

| Ferramenta | Versão | Uso no projeto |
| --- | --- | --- |
| Python | 3.15.2 | Funções Lambda e testes do backend |
| uv | 0.13.5 | Instalação dos pacotes Python |
| Node.js | 24.23.0 | AWS CDK e build do frontend |
| AWS CLI | 2.43.2 | Comandos dos data groups, disponíveis a partir dessa versão |

## Primeiros passos

Esta seção descreve a preparação do ambiente local, o deploy da stack e o acesso ao CRM.

### Preparação do ambiente local

Os comandos abaixo clonam o repositório, autorizam a configuração do mise no diretório clonado e instalam as ferramentas:

```sh
git clone https://github.com/dati-labs/samplecrm-using-datagroups.git
cd samplecrm-using-datagroups
mise trust
mise install
```

Os três primeiros comandos abaixo instalam as dependências do backend, da stack do CDK e do frontend. O último comando executa os 12 testes de unidade do backend e a verificação de tipos do CDK e do frontend:

```sh
mise exec -- uv pip install -r backend/requirements.txt -r infra/custom-resources/requirements.txt
mise exec -- npm --prefix infra ci
mise exec -- npm --prefix frontend ci
mise run test
```

O `.gitignore` exclui o arquivo `mise.local.toml` do controle de versão. O operador cria esse arquivo na raiz do repositório com o perfil da AWS CLI usado pelas tarefas de deploy e de operação:

```toml
[env]
AWS_PROFILE = "<perfil>"
```

> [!NOTE]
> O `mise.toml` define a região `us-east-2` e a variável `AWS_ENDPOINT_URL_RDS`. Essa variável direciona ao ambiente de preview todo comando `aws rds` e toda chamada do boto3 ao RDS executados pelo mise neste diretório.

### Deploy

O bootstrap do CDK é necessário uma única vez por conta na região `us-east-2`. O deploy gera os pacotes das funções Lambda e do frontend antes de publicar a stack `SampleCrm`:

```sh
mise run bootstrap
mise run deploy
```

No primeiro deploy, em 03/12/2026, cada cluster levou cerca de 6 minutos e 45 segundos para ficar disponível com a instância de escrita. Em seguida, cada data group levou cerca de 35 segundos para ficar ativo com o data group endpoint. O custom resource cria os três data groups um de cada vez, porque o Aurora cria um data group somente enquanto o cluster está no estado `available`.

> [!WARNING]
> A stack gera cobrança enquanto existir. A cobrança contínua inclui os dois clusters do Aurora, o VPC endpoint do AWS Secrets Manager, as 3 chaves do KMS e os 5 secrets do Secrets Manager. A AWS cobra os clusters pelo [preço padrão do Aurora](https://aws.amazon.com/rds/aurora/pricing/), com o armazenamento Aurora I/O-Optimized e uma capacidade de 0,5 a 4 ACUs (Aurora Capacity Units) por instância. A seção [Remoção do ambiente](#remoção-do-ambiente) descreve a exclusão desses recursos.

### Acesso ao CRM

O comando abaixo mostra o endereço do CRM, os três usuários da demonstração e a senha compartilhada por esses usuários:

```sh
mise run demo:password
```

## Roteiro da demonstração

O roteiro abaixo exercita as cinco capacidades dos data groups em cinco etapas. Cada etapa indica os comandos do operador e o resultado esperado. Os tempos citados foram medidos nos testes de 03/12/2026.

### 1. Isolamento por tenant

O operador entra no CRM com o usuário `acme` numa janela do navegador e com o usuário `globex` numa janela anônima. Cada janela mostra somente os 20 contatos do próprio tenant, como `Contato Acme 01` e `Contato Globex 01`.

### 2. Data groups, chaves e endpoints

O comando abaixo lista os data groups com o cluster, o status, a chave do KMS e o data group endpoint de cada um:

```sh
mise run dg:status
```

Os três data groups pertencem ao cluster `samplecrm-1`, cada um com uma chave do KMS diferente e um data group endpoint próprio.

### 3. Monitoramento por data group

O primeiro comando abaixo inicia em segundo plano uma carga de 300 segundos sobre o banco da Acme, com 16 sessões. O segundo comando mede, numa amostra de 10 segundos, as conexões, as transações por segundo e as operações de leitura e de escrita por segundo de cada data group:

```sh
mise run dg:load acme
mise run dg:metrics
```

Nos testes, o data group `acme` registrou 16 conexões e 595,8 transações por segundo durante a carga. No mesmo intervalo, os data groups `globex` e `initech` registraram 0,4 transação por segundo cada um. O item `pg_default` da saída corresponde ao data group padrão, que contém os bancos criados fora de um data group.

### 4. Movimentação entre clusters

Uma [movimentação](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-data-groups-moving.html) transfere um data group para outro cluster em duas fases. A preparação (`prepare-move`) valida o cluster de destino e cria nesse cluster os bancos e as roles do data group, enquanto a aplicação continua a ler e a gravar. A execução (`execute-move`) encerra as sessões abertas e transfere o armazenamento do data group para o cluster de destino.

O primeiro comando abaixo executa as duas fases da movimentação do data group `acme` para o cluster `samplecrm-2`. O segundo comando lista os eventos do data group `acme`:

```sh
mise run dg:move acme samplecrm-2
mise run dg:events acme
```

Nos testes, a preparação levou entre 30 e 40 segundos. A execução levou cerca de 13 segundos. Durante a execução, a API da Acme respondeu com o status 503 por cerca de 10 segundos. Nesse intervalo, a tela da Acme mostra o aviso de indisponibilidade, enquanto a tela da Globex continua a ser atualizada. No final, o data group `acme` pertence ao cluster `samplecrm-2`, com a mesma chave do KMS e o mesmo data group endpoint.

### 5. Restauração de um único data group

Uma [restauração](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-data-groups-backup.html) cria um cluster novo com os data groups escolhidos, no estado de um instante anterior. A janela de restauração de um data group é o intervalo de instantes em que o Aurora garante a presença desse data group na restauração. Nesta etapa, o operador restaura somente o data group `globex` no cluster temporário `samplecrm-restore` e executa a troca de endpoint para o data group restaurado, em sete passos:

1. O operador anota o horário atual em UTC, por exemplo com o comando `date -u +%Y-%m-%dT%H:%M:%SZ`.

2. O operador exclui contatos na tela da Globex.

3. O operador repete o comando abaixo até que o campo `LatestTime` ultrapasse o horário anotado:

   ```sh
   mise run dg:restore-window globex
   ```

   Nos testes, o fim da janela de restauração ficou de 2 a 5 minutos atrás do horário atual, aproximadamente.

4. O operador restaura o data group `globex` no horário anotado, como no exemplo abaixo:

   ```sh
   mise run dg:restore globex 2026-12-03T15:04:05Z
   ```

   Nos testes, o cluster `samplecrm-restore` ficou disponível 2 minutos e 11 segundos depois do pedido de restauração. A instância de escrita e o data group restaurado ficaram prontos 7 minutos e 43 segundos depois, num total de 9 minutos e 54 segundos. O data group restaurado manteve a chave do KMS do data group original.

5. O operador clica em Sair na tela da Globex.

6. O operador executa a troca de endpoint:

   ```sh
   mise run dg:switch-endpoint globex samplecrm-1 samplecrm-restore
   ```

   O Aurora não restaura os data group endpoints, portanto o data group restaurado é criado sem endpoint. A troca de endpoint desabilita o endpoint `samplecrm-globex` no data group original e habilita o mesmo nome no data group restaurado. Em seguida, o comando aguarda 60 segundos pela propagação do registro DNS. Nos testes, a troca de endpoint levou 17 segundos. O Aurora aceitou o nome `samplecrm-globex` no data group restaurado na primeira tentativa.

7. O operador entra novamente com o usuário `globex`. A tela da Globex mostra então os contatos excluídos no passo 2.

> [!WARNING]
> Uma consulta da Globex durante a troca de endpoint deixa a API da Globex indisponível por cerca de 5 minutos. Por isso o operador clica em Sair no passo 5, antes da troca de endpoint. A seção [Falha prolongada de DNS na troca de endpoint](#falha-prolongada-de-dns-na-troca-de-endpoint) descreve essa indisponibilidade.

### Retorno ao estado inicial

Antes do primeiro comando abaixo, o operador clica em Sair na tela da Globex, pelo mesmo motivo do passo 5 da etapa anterior. O primeiro comando executa a troca de endpoint de volta para o data group original e exclui o cluster `samplecrm-restore`. O segundo comando devolve o data group `acme` ao cluster `samplecrm-1`:

```sh
mise run dg:restore-cleanup globex
mise run dg:move acme samplecrm-1
```

Nos testes, a exclusão da instância e do cluster `samplecrm-restore` levou 9 minutos e 44 segundos. O data group original conserva as exclusões da etapa 5, portanto a tela da Globex volta a mostrar a lista sem os contatos excluídos.

## Remoção do ambiente

O comando abaixo remove a stack `SampleCrm`:

```sh
mise run destroy
```

A remoção exclui os bancos dos tenants, os data groups e os clusters, nessa ordem, porque o Aurora exclui somente data groups sem bancos de dados. As chaves do KMS ficam agendadas para exclusão em 7 dias.

> [!CAUTION]
> O cluster `samplecrm-restore` é criado pelo operador, fora da stack, com o DB subnet group e o security group da stack. Portanto o operador executa o `dg:restore-cleanup` antes do `destroy` quando houver uma restauração. Os testes de 03/12/2026 deixaram a stack implantada, portanto a remoção ainda carece de validação.

## Tarefas do mise

A tabela abaixo lista as tarefas definidas no [`mise.toml`](mise.toml), executadas com `mise run <tarefa>`:

| Tarefa | Argumentos | Efeito |
| --- | --- | --- |
| `test` | — | Execução dos testes do backend e da verificação de tipos do CDK e do frontend |
| `build` | — | Geração dos pacotes do backend, do custom resource e do frontend, por meio das subtarefas `build:backend`, `build:handlers` e `build:frontend` |
| `bootstrap` | — | Preparação da conta para o CDK na região `us-east-2` |
| `deploy` | — | Geração dos pacotes e deploy da stack `SampleCrm` |
| `destroy` | — | Remoção da stack `SampleCrm` |
| `demo:password` | — | Exibição do endereço do CRM, dos usuários e da senha da demonstração |
| `dg:status` | — | Listagem dos data groups com cluster, status, chave do KMS e data group endpoint |
| `dg:metrics` | — | Medição das conexões, das transações por segundo e das operações de leitura e de escrita por segundo de cada data group |
| `dg:load` | `[--seconds <1 a 600>] [--workers <1 a 32>] <tenant>` | Início em segundo plano da carga sobre o banco de um tenant (padrão de 300 segundos e 16 sessões) |
| `dg:move` | `<tenant> <cluster de destino>` | Movimentação do data group de um tenant para outro cluster |
| `dg:events` | `[--minutes <minutos>] <tenant>` | Listagem dos eventos do RDS do data group de um tenant (padrão de 1.440 minutos) |
| `dg:restore-window` | `<tenant>` | Exibição da janela de restauração do data group de um tenant |
| `dg:restore` | `<tenant> <instante em UTC>` | Restauração somente do data group de um tenant no cluster `samplecrm-restore` |
| `dg:switch-endpoint` | `<tenant> <cluster de origem> <cluster de destino>` | Troca de endpoint de um tenant, do data group do cluster de origem para o data group do cluster de destino |
| `dg:restore-cleanup` | `<tenant>` | Troca de endpoint de volta para o data group original e exclusão do cluster `samplecrm-restore` |

As tarefas `dg:*` e `demo:password` chamam o script [`scripts/dg.sh`](scripts/dg.sh). Esse script usa os comandos `aws rds` documentados no guia dos data groups.

> [!TIP]
> O comando `mise tasks` lista as tarefas no terminal. O comando `mise run <tarefa> --help` mostra os argumentos de uma tarefa.

## Particularidades do ambiente de preview

Os deploys e os testes de 03/12/2026 revelaram seis comportamentos ausentes da documentação. O código deste repositório trata cada um desses comportamentos.

### Consulta da rede com as credenciais do chamador

O ambiente de preview consulta as subnets e os security groups com as credenciais do chamador da API do RDS, que neste projeto é a role do custom resource. Sem a permissão `ec2:DescribeSubnets`, a criação do DB subnet group falha com a mensagem "Missing necessary credentials". Por isso a role do custom resource recebe as permissões de leitura `ec2:Describe*`.

### Service-linked role própria

A primeira criação de cluster na conta cria a service-linked role `AWSServiceRoleForRDSPreview`, do serviço `rds-preview.amazonaws.com`, também com as credenciais do chamador da API. Sem a permissão `iam:CreateServiceLinkedRole` para esse serviço, a criação do cluster falha com a mensagem "Unable to create the resource. Verify that you have permission to create service linked role". Por isso essa permissão da role do custom resource aceita os serviços `rds.amazonaws.com` e `rds-preview.amazonaws.com`.

### Autoridade certificadora própria

A autoridade certificadora "Amazon RDS Preview us-east-2 Root CA RSA2048 G1" emite os certificados das instâncias do ambiente de preview. O certificado raiz dessa autoridade consta do bundle global de certificados do RDS e está ausente do bundle regional da `us-east-2`. Por isso o build do backend empacota o bundle global.

### Domínio dos data group endpoints

A documentação mostra data group endpoints no domínio `data-group.<região>.rds.amazonaws.com`. No ambiente de preview, os endpoints usam o domínio `data-group.us-east-2.rds-preview.amazonaws.com`, como em `samplecrm-acme.cfkq64swwawx.data-group.us-east-2.rds-preview.amazonaws.com`. O custom resource lê o endpoint na resposta da API, portanto o backend recebe sempre o domínio correto.

### Falha transitória de TLS na movimentação

Logo depois do `execute-move`, a verificação do nome do host falhou por cerca de 5 segundos, porque o certificado apresentado pelo banco omitia o nome do data group endpoint. O backend trata esse erro como uma indisponibilidade temporária do banco. Portanto o backend repete a conexão por até 10 segundos e, ao fim desse prazo, responde com o status 503.

### Falha prolongada de DNS na troca de endpoint

O nome de um data group endpoint é único na conta e na região, portanto a troca de endpoint desabilita o nome no data group original antes de habilitar o mesmo nome no data group restaurado. Entre as duas operações, os servidores DNS autoritativos responderam que o nome era inexistente (NXDOMAIN) por um intervalo de 10 a 64 segundos nos testes. Depois de uma consulta nesse intervalo, o backend falhou ao resolver o nome por cerca de 5 minutos, embora os servidores autoritativos já publicassem o registro novo. As duas medições registraram cerca de 4 minutos e 55 segundos e cerca de 4 minutos e 50 segundos de indisponibilidade, com sucessos intermitentes antes da recuperação completa. A hipótese mais provável é o cache da resposta negativa no resolvedor DNS da VPC.

O roteiro adota duas medidas contra essa falha. A primeira medida é o logout do usuário da Globex antes da troca, de forma que nenhuma consulta da Globex ocorre enquanto o nome está sem registro. A segunda medida é a espera de 60 segundos no fim do `dg:switch-endpoint`, porque os servidores autoritativos publicaram o registro novo até 5 segundos depois do fim da troca. Nos testes, uma consulta feita 1 segundo depois do fim da troca falhou. Numa troca do endpoint `samplecrm-initech` com as duas medidas, a primeira consulta depois do comando recebeu os 20 contatos da Initech.

## Limitações conhecidas

O custom resource do projeto ignora as atualizações de propriedades. Uma mudança na configuração de um cluster ou de um data group exige a substituição do recurso, por exemplo com um novo identificador lógico no CDK.

A política do IAM (Identity and Access Management) que permite o uso das chaves do KMS adota o [exemplo da documentação dos data groups](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-data-groups-encrypting.html), com um acréscimo. O exemplo da documentação condiciona o uso da chave ao serviço `rds.<região>.amazonaws.com`. A política deste projeto aceita também o serviço `rds-preview.<região>.amazonaws.com`, porque a documentação omite o nome usado pelo ambiente de preview.

A troca de endpoint da etapa 5 depende de uma pausa nas consultas da Globex. Numa aplicação real, as consultas continuam durante a troca, portanto a aplicação ficaria sem acesso ao banco por cerca de 5 minutos. A documentação recomenda um nome novo para o endpoint do data group restaurado quando o endpoint original ainda existe. Com um nome novo, a aplicação consulta o nome somente depois da publicação do registro. Porém o nome novo exige uma mudança na configuração da aplicação.

A demonstração deixa fora do escopo o retorno do data group restaurado ao cluster `samplecrm-1`. Esse retorno exigiria uma movimentação para o cluster `samplecrm-1`. Porém a movimentação exige um cluster de destino sem data group, sem banco e sem role `DATAGROUP_CONSTRAINED` com os mesmos nomes do data group movido. A documentação omite um procedimento seguro para remover esses três objetos do cluster `samplecrm-1`.

A conta usada nos testes tem o limite de 10 execuções simultâneas do Lambda. Durante uma movimentação, cada requisição da Acme ocupa uma execução por até 10 segundos. Num teste com 4 requisições por segundo, as execuções atingiram esse limite. Consequentemente, o API Gateway respondeu com o status 503 também para a Globex por cerca de 4 segundos. Cada tela mantém no máximo uma requisição em andamento, portanto a demonstração com duas telas abertas fica abaixo desse limite. Uma conta com o limite padrão de 1.000 execuções simultâneas suporta essa carga com ampla margem.

## Referências

A lista abaixo indica a documentação consultada na construção deste repositório:

- [Working with Aurora data groups](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-data-groups.html) (página inicial do guia dos data groups)
- [Getting started with Aurora data groups](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-data-groups-getting-started.html) (tutorial com a AWS CLI e um cliente SQL)
- [Aurora data groups requirements and considerations](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-data-groups-reqs-limits.html) (requisitos e recursos sem suporte no preview)
- [Working with the database preview environment](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/working-with-the-apg-database-preview-environment.html) (limites do ambiente de preview)
- [Documentação do mise](https://mise.jdx.dev/getting-started.html)
- [Guia do AWS CDK v2](https://docs.aws.amazon.com/cdk/v2/guide/home.html)
