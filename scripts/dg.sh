#!/usr/bin/env bash
# Operator commands of the data group demonstration, called by the dg:* and demo:* mise tasks.
# The AWS CLI commands follow the Aurora data groups guide. AWS_ENDPOINT_URL_RDS (mise.toml)
# sends every RDS command to the database preview environment.
set -euo pipefail

STACK=SampleCrm
OPS_FUNCTION=samplecrm-ops
RESTORE_CLUSTER=samplecrm-restore
SUBNET_GROUP=samplecrm
mkdir -p build

output() {
  aws cloudformation describe-stacks --stack-name "$STACK" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}

# Identifier of the data group of tenant $1 on cluster $2. Without $2, the cluster is the one
# that holds the original data group (any cluster except the restore cluster).
data_group() {
  local filter id
  if [ -n "${2:-}" ]; then
    filter="DataGroupName=='$1' && DBClusterIdentifier=='$2'"
  else
    filter="DataGroupName=='$1' && DBClusterIdentifier!='$RESTORE_CLUSTER'"
  fi
  id=$(aws rds describe-data-groups --query "DataGroups[?$filter].DataGroupIdentifier | [0]" --output text)
  if [ "$id" = None ]; then
    echo "Data group $1 não encontrado." >&2
    exit 1
  fi
  echo "$id"
}

field() {
  aws rds describe-data-groups --data-group-identifier "$1" --query "DataGroups[0].$2" --output text
}

# Waits until data group $1 reaches status $2 and prints each status with the time.
wait_status() {
  local status
  while sleep 5; do
    status=$(field "$1" Status)
    echo "$(date -u +%T) $status"
    [ "$status" = "$2" ] && return
    case "$status" in
      creating | restoring | modifying | preparing-for-move | ready-to-move | move-in-progress | cancelling-move) ;;
      *)
        echo "Status inesperado: $status" >&2
        exit 1
        ;;
    esac
  done
}

status() {
  aws rds describe-data-groups --output table \
    --query "DataGroups[].{DataGroup:DataGroupName,Cluster:DBClusterIdentifier,Status:Status,KmsKeyId:KmsKeyId,Endpoint:Endpoint}"
}

metrics() {
  aws lambda invoke --function-name "$OPS_FUNCTION" --cli-binary-format raw-in-base64-out --cli-read-timeout 120 \
    --payload '{"action":"metrics"}' build/metrics.json >/dev/null
  python -m json.tool --no-ensure-ascii build/metrics.json
}

load() {
  aws lambda invoke --function-name "$OPS_FUNCTION" --invocation-type Event --cli-binary-format raw-in-base64-out \
    --payload "$(printf '{"action":"load","tenant":"%s","seconds":%d,"workers":%d}' "$1" "$2" "$3")" /dev/null >/dev/null
  echo "Carga iniciada sobre o tenant $1 por $2 segundos, com $3 sessões."
}

move() {
  local id
  id=$(data_group "$1")
  aws rds move-data-group --data-group-identifier "$id" --move-operation prepare-move \
    --target-db-cluster-identifier "$2" --query DataGroup.Status --output text
  wait_status "$id" ready-to-move
  aws rds move-data-group --data-group-identifier "$id" --move-operation execute-move \
    --target-db-cluster-identifier "$2" --query DataGroup.Status --output text
  wait_status "$id" active
  aws rds describe-data-groups --data-group-identifier "$id" --output table \
    --query "DataGroups[0].{DataGroup:DataGroupName,Cluster:DBClusterIdentifier,KmsKeyId:KmsKeyId,Endpoint:Endpoint}"
}

events() {
  aws rds describe-events --source-type data-group --source-identifier "$(data_group "$1")" --duration "$2" \
    --query "Events[].[Date,Message]" --output table
}

restore_window() {
  aws rds describe-data-group-restore-windows --data-group-identifier "$(data_group "$1")"
}

restore() {
  local id source
  id=$(data_group "$1")
  source=$(field "$id" DBClusterIdentifier)
  if ! aws rds describe-db-clusters --db-cluster-identifier "$RESTORE_CLUSTER" >/dev/null 2>&1; then
    aws rds restore-db-cluster-to-point-in-time \
      --db-cluster-identifier "$RESTORE_CLUSTER" \
      --source-db-cluster-identifier "$source" \
      --restore-to-time "$2" \
      --data-group-restore-configurations "[{\"DataGroupIdentifier\": \"$id\"}]" \
      --db-subnet-group-name "$SUBNET_GROUP" \
      --vpc-security-group-ids "$(output DbSecurityGroupId)" \
      --storage-type aurora-iopt1 \
      --serverless-v2-scaling-configuration MinCapacity=0.5,MaxCapacity=4 \
      --query DBCluster.Status --output text
  fi
  echo "$(date -u +%T) aguardando o cluster $RESTORE_CLUSTER"
  aws rds wait db-cluster-available --db-cluster-identifier "$RESTORE_CLUSTER"
  # A restored DB cluster has no DB instance, and its data groups stay restoring until a writer exists.
  if ! aws rds describe-db-instances --db-instance-identifier "$RESTORE_CLUSTER-writer" >/dev/null 2>&1; then
    aws rds create-db-instance --db-instance-identifier "$RESTORE_CLUSTER-writer" \
      --db-cluster-identifier "$RESTORE_CLUSTER" --db-instance-class db.serverless --engine aurora-postgresql \
      --query DBInstance.DBInstanceStatus --output text
  fi
  echo "$(date -u +%T) aguardando a instância $RESTORE_CLUSTER-writer"
  aws rds wait db-instance-available --db-instance-identifier "$RESTORE_CLUSTER-writer"
  wait_status "$(data_group "$1" "$RESTORE_CLUSTER")" active
  status
}

# Moves the data group endpoint samplecrm-<tenant> from the data group on cluster $2 to the one on cluster $3.
switch_endpoint() {
  local from to name="samplecrm-$1" attempt
  from=$(data_group "$1" "$2")
  to=$(data_group "$1" "$3")
  aws rds modify-data-group --data-group-identifier "$from" --no-enable-endpoint --query DataGroup.Status --output text
  wait_status "$from" active
  # The endpoint name is unique in the account and Region, so it becomes free only after the disable ends.
  for attempt in $(seq 1 30); do
    if aws rds modify-data-group --data-group-identifier "$to" --enable-endpoint --data-group-endpoint-name "$name" \
      --query DataGroup.Status --output text; then
      break
    fi
    [ "$attempt" = 30 ] && exit 1
    echo "$(date -u +%T) nome $name ainda em uso; nova tentativa em 10 segundos"
    sleep 10
  done
  wait_status "$to" active
  # The name has no DNS record during the switch, and a resolver that asks then caches the negative answer
  # (about 5 minutes in the VPC). shortcut: fixed wait for Route 53 to publish the record on every name
  # server, replace it with a query to each authoritative server if 60 seconds prove too short.
  echo "$(date -u +%T) aguardando 60 segundos pela propagação do registro DNS"
  sleep 60
  aws rds describe-data-groups --data-group-identifier "$to" --output table \
    --query "DataGroups[0].{DataGroup:DataGroupName,Cluster:DBClusterIdentifier,Endpoint:Endpoint}"
}

restore_cleanup() {
  local endpoint original
  endpoint=$(field "$(data_group "$1" "$RESTORE_CLUSTER")" Endpoint)
  if [ "$endpoint" != None ]; then
    original=$(field "$(data_group "$1")" DBClusterIdentifier)
    switch_endpoint "$1" "$RESTORE_CLUSTER" "$original"
  fi
  aws rds delete-db-instance --db-instance-identifier "$RESTORE_CLUSTER-writer" \
    --query DBInstance.DBInstanceStatus --output text
  aws rds wait db-instance-deleted --db-instance-identifier "$RESTORE_CLUSTER-writer"
  aws rds delete-db-cluster --db-cluster-identifier "$RESTORE_CLUSTER" --skip-final-snapshot \
    --query DBCluster.Status --output text
  aws rds wait db-cluster-deleted --db-cluster-identifier "$RESTORE_CLUSTER"
  echo "Cluster $RESTORE_CLUSTER excluído."
}

password() {
  echo "Endereço: $(output SiteUrl)"
  echo "Usuários: acme, globex, initech"
  echo "Senha: $(aws secretsmanager get-secret-value --secret-id "$(output DemoPasswordSecretArn)" \
    --query SecretString --output text)"
}

command=$1
shift
case "$command" in
  status | metrics | load | move | events | restore | password) "$command" "$@" ;;
  restore-window) restore_window "$@" ;;
  switch-endpoint) switch_endpoint "$@" ;;
  restore-cleanup) restore_cleanup "$@" ;;
  *)
    echo "Comando desconhecido: $command" >&2
    exit 2
    ;;
esac
