# SampleCRM — demonstração dos data groups do Aurora PostgreSQL

Este repositório contém um CRM (Customer Relationship Management) multi-tenant mínimo que demonstra os data groups do Amazon Aurora PostgreSQL, recurso em preview desde 02/12/2026.

Um data group é um contêiner de um ou mais bancos de dados dentro de um cluster do Aurora, gerenciado como uma unidade. O Aurora criptografa, monitora, move e restaura cada data group como um todo. Cada data group corresponde a um tablespace de mesmo nome, portanto um banco criado nesse tablespace pertence ao data group. Cada data group também pode ter um data group endpoint, que é um nome DNS próprio do data group. Depois de uma movimentação, esse nome aponta para o cluster de destino.

Cada um dos 3 tenants da demonstração (`acme`, `globex` e `initech`) possui um data group próprio, com uma chave própria do AWS KMS (Key Management Service), um data group endpoint próprio e um banco de dados com 20 contatos de exemplo. A demonstração exercita cinco capacidades dos data groups: a chave do KMS por data group, o data group endpoint por tenant, o monitoramento da carga por data group, a movimentação entre clusters e a restauração de um único data group.

## A arquitetura da solução

O frontend é uma aplicação React distribuída pelo Amazon CloudFront a partir de um bucket do Amazon S3. A aplicação tem duas telas: o login gerenciado do Amazon Cognito e a lista de contatos do tenant. A lista de contatos é atualizada 2 segundos depois do fim de cada atualização. Quando uma atualização falha, a tela mostra um aviso de indisponibilidade do banco até a próxima atualização bem-sucedida.

O Amazon Cognito autentica os usuários. Cada usuário possui o atributo imutável `custom:tenant_id`, gravado na criação do usuário. O ID token emitido pelo Cognito contém esse atributo.

A API HTTP do Amazon API Gateway valida o ID token e encaminha cada requisição para a função Lambda do backend. O CloudFront publica essa API no mesmo domínio do frontend, sob o caminho `/api/*`.

A função Lambda do backend (`backend/src/api.py`) lê o tenant no ID token e conecta-se somente ao banco de dados desse tenant, por meio do data group endpoint do tenant e da role de aplicação `<tenant>_app`. Cada requisição abre uma conexão nova, portanto o backend resolve o endpoint novamente depois de uma movimentação ou de uma troca de endpoint. Quando a conexão falha, o backend repete a tentativa a cada segundo por até 10 segundos. Ao fim desse prazo, o backend responde com o status 503.

Os dois clusters do Aurora PostgreSQL 19.0 (`samplecrm-1` e `samplecrm-2`) pertencem ao ambiente de preview do Amazon RDS (Relational Database Service), na região `us-east-2`. Cada cluster usa o armazenamento Aurora I/O-Optimized e uma instância de escrita da classe `db.serverless`. O cluster `samplecrm-1` contém os três data groups. O cluster `samplecrm-2` serve de destino para a movimentação.

O custom resource do projeto (`infra/custom-resources/handler.py`) cria o DB subnet group, os dois clusters, os três data groups e os três usuários da demonstração no Cognito. Esse custom resource chama a API do RDS no endpoint `rds-preview.us-east-2.amazonaws.com`, porque o CloudFormation não oferece um tipo de recurso para os data groups. Além disso, os tipos de recurso do RDS no CloudFormation atuam somente sobre o ambiente regular do RDS.

O Aurora associa as roles do PostgreSQL a cada data group por meio de mapeamentos de role. O mapeamento `DATAGROUP_CONSTRAINED` vincula a role a um único data group. Uma role com esse mapeamento conecta-se somente aos bancos do próprio data group e acompanha o data group numa movimentação. O mapeamento `EXPECT_NAME_MATCH` serve para roles usadas em todo o cluster, como o administrador. Numa movimentação, uma role com esse mapeamento precisa existir com o mesmo nome no cluster de destino.

O provisionador SQL (`backend/src/provision.py`) prepara o banco de cada tenant depois que o data group fica ativo. O provisionador mapeia o administrador `postgres` como `EXPECT_NAME_MATCH` (requisito da movimentação), cria a role `<tenant>_app` e mapeia essa role como `DATAGROUP_CONSTRAINED`. Em seguida, o provisionador cria o banco `crm_<tenant>` no tablespace do data group e cria a tabela de contatos com os 20 contatos de exemplo. Na remoção da stack, o provisionador exclui o banco do tenant, porque o Aurora exclui somente um data group sem bancos de dados.

A função de operação `samplecrm-ops` (`backend/src/ops.py`) executa dentro da VPC (Virtual Private Cloud) as consultas SQL de monitoramento da documentação dos data groups e o gerador de carga. As tarefas `dg:metrics` e `dg:load` do mise, o gerenciador de ferramentas e de tarefas do projeto, invocam essa função. Os clusters aceitam conexões somente de dentro da VPC, por isso o computador do operador consulta os bancos por meio dessa função.

## Os pré-requisitos

A demonstração exige uma conta da AWS com acesso ao ambiente de preview do RDS e um perfil da AWS CLI com permissão de administrador nessa conta. O mise instala as demais ferramentas nas versões fixadas no `mise.toml`:

- Python 3.15.2
- uv 0.13.5
- Node.js 24.23.0
- AWS CLI 2.43.2, a primeira versão com os comandos dos data groups

O arquivo `mise.local.toml`, excluído do controle de versão, define o perfil da AWS CLI:

```toml
[env]
AWS_PROFILE = "<perfil>"
```

O `mise.toml` define a região `us-east-2` e a variável `AWS_ENDPOINT_URL_RDS`. Essa variável direciona todo comando `aws rds` e toda chamada do boto3 ao RDS para o ambiente de preview.

## A preparação do ambiente local

Os comandos abaixo instalam as ferramentas, confiam na configuração local e executam os testes:

```sh
mise trust
mise install
mise run test
```

## O deploy

O bootstrap do CDK (Cloud Development Kit) é necessário uma única vez por conta na região `us-east-2`. O deploy gera os pacotes das funções Lambda e do frontend antes de publicar a stack `SampleCrm`:

```sh
mise run bootstrap
mise run deploy
```

No primeiro deploy, em 03/12/2026, cada cluster levou cerca de 6 minutos e 45 segundos para ficar disponível com a instância de escrita. Em seguida, cada data group levou cerca de 35 segundos para ficar ativo com o data group endpoint. O custom resource cria os três data groups um de cada vez, porque o Aurora cria um data group somente enquanto o cluster está no estado `available`.

O comando abaixo mostra o endereço do CRM, os usuários e a senha da demonstração:

```sh
mise run demo:password
```

## O roteiro da demonstração

O roteiro abaixo combina as cinco capacidades dos data groups em cinco etapas. Cada etapa indica os comandos do operador e o resultado esperado. Os tempos citados foram medidos nos testes de 03/12/2026.

### 1. O isolamento por tenant

O operador entra no CRM com o usuário `acme` numa janela do navegador e com o usuário `globex` numa janela anônima. Cada janela mostra somente os 20 contatos do próprio tenant, como `Contato Acme 01` e `Contato Globex 01`.

### 2. Os data groups, as chaves e os endpoints

O comando abaixo lista os data groups. Os três data groups pertencem ao cluster `samplecrm-1`, cada um com uma chave do KMS diferente e um data group endpoint próprio:

```sh
mise run dg:status
```

### 3. O monitoramento por data group

O primeiro comando abaixo inicia em segundo plano uma carga de 300 segundos sobre o banco da Acme, com 16 sessões. O segundo comando mede, numa amostra de 10 segundos, as conexões, as transações por segundo e as operações de leitura e de escrita por segundo de cada data group:

```sh
mise run dg:load acme
mise run dg:metrics
```

Nos testes, o data group `acme` registrou 16 conexões e 595,8 transações por segundo durante a carga. No mesmo intervalo, os data groups `globex` e `initech` registraram 0,4 transação por segundo cada um.

### 4. A movimentação entre clusters

O primeiro comando abaixo prepara e executa a movimentação do data group `acme` para o cluster `samplecrm-2`. O segundo comando lista os eventos do data group `acme`:

```sh
mise run dg:move acme samplecrm-2
mise run dg:events acme
```

Nos testes, a preparação (`prepare-move`) levou entre 30 e 40 segundos. A execução (`execute-move`) levou cerca de 13 segundos. Durante a execução, a API da Acme respondeu com o status 503 por cerca de 10 segundos. Nesse intervalo, a tela da Acme mostra o aviso de indisponibilidade, enquanto a tela da Globex continua a ser atualizada. No final, o data group `acme` aparece no cluster `samplecrm-2` com a mesma chave do KMS.

### 5. A restauração de um único data group

O operador anota o horário em UTC e, em seguida, exclui contatos na tela da Globex. A restauração exige que a janela de restauração do data group alcance o horário anotado. Nos testes, o fim da janela ficou de 2 a 5 minutos atrás do horário atual, aproximadamente. Portanto o operador repete o primeiro comando abaixo até que o campo `LatestTime` ultrapasse o horário anotado. O segundo comando restaura somente o data group `globex` no cluster temporário `samplecrm-restore`, no instante anotado:

```sh
mise run dg:restore-window globex
mise run dg:restore globex 2026-12-03T15:04:05Z
```

Nos testes, o cluster `samplecrm-restore` ficou disponível 2 minutos e 11 segundos depois do pedido de restauração. A instância de escrita e o data group restaurado ficaram prontos 7 minutos e 43 segundos depois, num total de 9 minutos e 54 segundos. O data group restaurado manteve a chave do KMS do data group original.

O Aurora não restaura os data group endpoints, portanto o data group restaurado é criado sem endpoint. O comando abaixo desabilita o endpoint `samplecrm-globex` no data group original, habilita o mesmo nome no data group restaurado e aguarda 60 segundos pela propagação do registro DNS. Uma consulta da Globex durante a troca deixa a API da Globex indisponível por cerca de 5 minutos. Por isso o operador clica em Sair na tela da Globex antes do comando e entra novamente com o usuário `globex` depois do fim do comando. A tela da Globex passa então a mostrar os contatos excluídos:

```sh
mise run dg:switch-endpoint globex samplecrm-1 samplecrm-restore
```

Nos testes, a troca do endpoint levou 17 segundos. O Aurora aceitou o nome `samplecrm-globex` no data group restaurado na primeira tentativa. A seção "As particularidades do ambiente de preview" descreve a indisponibilidade de 5 minutos.

## O retorno ao estado inicial

O primeiro comando abaixo devolve o data group endpoint ao data group original e exclui o cluster `samplecrm-restore`. Antes desse comando, o operador clica em Sair na tela da Globex, pelo mesmo motivo da troca de endpoint da etapa 5. O segundo comando devolve o data group `acme` ao cluster `samplecrm-1`:

```sh
mise run dg:restore-cleanup globex
mise run dg:move acme samplecrm-1
```

Nos testes, a exclusão da instância e do cluster `samplecrm-restore` levou 9 minutos e 44 segundos.

## A remoção do ambiente

O comando abaixo remove a stack `SampleCrm`. A remoção exclui os bancos dos tenants, os data groups e os clusters, nessa ordem, porque o Aurora exclui somente data groups sem bancos de dados. As chaves do KMS ficam agendadas para exclusão em 7 dias:

```sh
mise run destroy
```

Os testes de 03/12/2026 deixaram a stack implantada, portanto a remoção ainda carece de validação. O cluster `samplecrm-restore` é criado pelo operador, fora da stack, com o DB subnet group e o security group da stack. Portanto o operador executa o `dg:restore-cleanup` antes do `destroy` quando houver uma restauração.

## As particularidades do ambiente de preview

Os deploys e os testes de 03/12/2026 revelaram seis comportamentos ausentes da documentação. O código deste repositório trata cada um desses comportamentos.

O primeiro comportamento é a consulta da rede com as credenciais do chamador da API. O ambiente de preview consulta as subnets e os security groups com as credenciais da role do custom resource. Sem a permissão `ec2:DescribeSubnets`, a criação do DB subnet group falha com a mensagem "Missing necessary credentials". Por isso a role do custom resource recebe as permissões de leitura `ec2:Describe*`.

O segundo comportamento é a service-linked role própria do ambiente de preview. A primeira criação de cluster na conta cria a role `AWSServiceRoleForRDSPreview`, do serviço `rds-preview.amazonaws.com`, também com as credenciais do chamador da API. Sem essa permissão, a criação do cluster falha com a mensagem "Unable to create the resource. Verify that you have permission to create service linked role". Por isso a permissão `iam:CreateServiceLinkedRole` da role do custom resource aceita os serviços `rds.amazonaws.com` e `rds-preview.amazonaws.com`.

O terceiro comportamento é a autoridade certificadora própria do ambiente de preview. Os certificados das instâncias são emitidos pela autoridade "Amazon RDS Preview us-east-2 Root CA RSA2048 G1". Esse certificado raiz consta do bundle global do RDS e está ausente do bundle regional da `us-east-2`. Por isso o build do backend empacota o bundle global.

O quarto comportamento é o domínio dos data group endpoints. A documentação mostra endpoints no domínio `data-group.<região>.rds.amazonaws.com`. No ambiente de preview, os endpoints usam o domínio `data-group.us-east-2.rds-preview.amazonaws.com`, como em `samplecrm-acme.cfkq64swwawx.data-group.us-east-2.rds-preview.amazonaws.com`. O custom resource lê o endpoint na resposta da API, portanto o backend recebe sempre o domínio correto.

O quinto comportamento é uma falha transitória de TLS durante a movimentação. Logo depois do `execute-move`, a verificação do nome do host falhou por cerca de 5 segundos, porque o certificado apresentado pelo banco omitia o nome do data group endpoint. O backend trata esse erro como uma indisponibilidade temporária do banco. Portanto o backend repete a conexão por até 10 segundos e, ao fim desse prazo, responde com o status 503.

O sexto comportamento é a falha prolongada de DNS depois da troca de um data group endpoint. O nome do endpoint é único na conta e na região, portanto a troca desabilita o nome no data group original antes de habilitar o mesmo nome no data group restaurado. Entre as duas operações, os servidores DNS autoritativos responderam que o nome era inexistente (NXDOMAIN) por um intervalo de 10 a 64 segundos nos testes. Depois de uma consulta nesse intervalo, o backend falhou ao resolver o nome por cerca de 5 minutos, embora os servidores autoritativos já publicassem o registro novo. As duas medições registraram cerca de 4 minutos e 55 segundos e cerca de 4 minutos e 50 segundos de indisponibilidade, com sucessos intermitentes antes da recuperação completa. A hipótese mais provável é o cache da resposta negativa no resolvedor DNS da VPC.

O roteiro adota duas medidas contra essa falha. A primeira medida é o encerramento da sessão da Globex durante a troca, de forma que nenhuma consulta da Globex ocorre enquanto o nome está sem registro. A segunda medida é a espera de 60 segundos no fim do `dg:switch-endpoint`, porque os servidores autoritativos publicaram o registro novo até 5 segundos depois do fim da troca. Nos testes, uma consulta feita 1 segundo depois do fim da troca falhou. Numa troca do endpoint `samplecrm-initech` com as duas medidas, a primeira consulta depois do comando recebeu os 20 contatos da Initech.

## As limitações conhecidas

O custom resource do projeto ignora as atualizações de propriedades. Uma mudança na configuração de um cluster ou de um data group exige a substituição do recurso, por exemplo com um novo identificador lógico no CDK.

A política do IAM (Identity and Access Management) que permite o uso das chaves do KMS segue o exemplo da documentação dos data groups. O exemplo da documentação condiciona o uso da chave ao serviço `rds.<região>.amazonaws.com`. A política deste projeto aceita também o serviço `rds-preview.<região>.amazonaws.com`, porque a documentação omite o nome usado pelo ambiente de preview.

A troca de endpoint da etapa 5 depende de uma pausa nas consultas da Globex. Numa aplicação real, as consultas continuam durante a troca, portanto a aplicação ficaria sem acesso ao banco por cerca de 5 minutos. A documentação recomenda um nome novo para o endpoint do data group restaurado quando o endpoint original ainda existe. Com um nome novo, a aplicação consulta o nome somente depois da publicação do registro. Porém o nome novo exige uma mudança na configuração da aplicação.

A demonstração deixa fora do escopo o retorno do data group restaurado ao cluster `samplecrm-1`. Esse retorno exigiria uma movimentação para o cluster `samplecrm-1`. Porém a movimentação exige um cluster de destino sem data group, sem banco e sem role `DATAGROUP_CONSTRAINED` com os mesmos nomes do data group movido. A documentação omite um procedimento seguro para remover esses três objetos do cluster `samplecrm-1`.

O ambiente de preview exclui cada cluster 60 dias depois da criação, junto com os backups e os snapshots desse cluster.

A conta usada nos testes tem o limite de 10 execuções simultâneas do Lambda. Durante uma movimentação, cada requisição da Acme ocupa uma execução por até 10 segundos. Num teste com 4 requisições por segundo, as execuções atingiram esse limite. Consequentemente, o API Gateway respondeu com o status 503 também para a Globex por cerca de 4 segundos. Cada tela mantém no máximo uma requisição em andamento, portanto a demonstração com duas telas abertas fica abaixo desse limite. Uma conta com o limite padrão de 1.000 execuções simultâneas suporta essa carga com ampla margem.
