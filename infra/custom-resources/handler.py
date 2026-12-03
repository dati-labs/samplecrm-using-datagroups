"""Custom resources that call the Amazon RDS API of the database preview environment.

CloudFormation has no resource type for data groups, and its RDS resource types reach only the
regular RDS environment. The AWS_ENDPOINT_URL_RDS variable of this function sends every RDS
call to the preview endpoint (rds-preview.us-east-2.amazonaws.com).

The CDK Provider framework calls on_event once per request and is_complete every 30 seconds
until it returns IsComplete. Names come from the resource properties, so a failed create
still deletes what it created.
"""

import boto3
from botocore.exceptions import ClientError

rds = boto3.client("rds")
cognito = boto3.client("cognito-idp")
secrets = boto3.client("secretsmanager")

ENGINE = "aurora-postgresql"
MISSING = {
    "DBSubnetGroupNotFoundFault",
    "DBClusterNotFoundFault",
    "DBInstanceNotFound",
    "DataGroupNotFoundFault",
    "UserNotFoundException",
}


def on_event(event, _context):
    props, request = event["ResourceProperties"], event["RequestType"]
    kind = props["Kind"]
    if request == "Create":
        return {"PhysicalResourceId": CREATE[kind](props)}
    if request == "Delete":
        try:
            DELETE[kind](props, event["PhysicalResourceId"])
        except ClientError as error:
            if _code(error) not in MISSING:
                raise
    # shortcut: Update changes nothing in the preview environment; replace the resource instead.
    return {"PhysicalResourceId": event["PhysicalResourceId"]}


def is_complete(event, _context):
    props, resource_id = event["ResourceProperties"], event["PhysicalResourceId"]
    kind = props["Kind"]
    if event["RequestType"] == "Delete":
        return {"IsComplete": GONE[kind](props, resource_id) if kind in GONE else True}
    data = READY[kind](props, resource_id) if kind in READY else {}
    return {"IsComplete": data is not None, "Data": data or {}}


def _code(error: ClientError) -> str:
    return error.response["Error"]["Code"]


def _secret(arn: str) -> str:
    return secrets.get_secret_value(SecretId=arn)["SecretString"]


# DB subnet group of the preview environment, separate from the subnet groups of the regular environment.
def _create_subnet_group(props) -> str:
    rds.create_db_subnet_group(
        DBSubnetGroupName=props["Name"],
        DBSubnetGroupDescription="Subnets of the samplecrm Aurora clusters",
        SubnetIds=props["SubnetIds"],
    )
    return props["Name"]


def _delete_subnet_group(props, _resource_id) -> None:
    rds.delete_db_subnet_group(DBSubnetGroupName=props["Name"])


# Aurora PostgreSQL cluster with a writer DB instance, as in "Getting started with Aurora data groups".
def _writer(cluster_id: str) -> str:
    return f"{cluster_id}-writer"


def _create_cluster(props) -> str:
    cluster_id = props["ClusterId"]
    rds.create_db_cluster(
        DBClusterIdentifier=cluster_id,
        Engine=ENGINE,
        EngineVersion=props["EngineVersion"],
        StorageType="aurora-iopt1",
        MasterUsername="postgres",
        MasterUserPassword=_secret(props["AdminSecretArn"]),
        DBSubnetGroupName=props["SubnetGroupName"],
        VpcSecurityGroupIds=[props["SecurityGroupId"]],
        ServerlessV2ScalingConfiguration={"MinCapacity": 0.5, "MaxCapacity": 4},
    )
    rds.create_db_instance(
        DBInstanceIdentifier=_writer(cluster_id),
        DBClusterIdentifier=cluster_id,
        DBInstanceClass="db.serverless",
        Engine=ENGINE,
    )
    return cluster_id


def _cluster_ready(props, _resource_id):
    cluster = rds.describe_db_clusters(DBClusterIdentifier=props["ClusterId"])["DBClusters"][0]
    writer = rds.describe_db_instances(DBInstanceIdentifier=_writer(props["ClusterId"]))["DBInstances"][0]
    if cluster["Status"] != "available" or writer["DBInstanceStatus"] != "available":
        return None
    return {"Endpoint": cluster["Endpoint"]}


def _delete_cluster(props, _resource_id) -> None:
    rds.delete_db_instance(DBInstanceIdentifier=_writer(props["ClusterId"]))


def _cluster_gone(props, _resource_id) -> bool:
    # The tutorial deletes the DB instance first and the DB cluster after the instance is gone.
    try:
        cluster = rds.describe_db_clusters(DBClusterIdentifier=props["ClusterId"])["DBClusters"][0]
    except ClientError as error:
        if _code(error) in MISSING:
            return True
        raise
    if not cluster["DBClusterMembers"] and cluster["Status"] == "available":
        rds.delete_db_cluster(DBClusterIdentifier=props["ClusterId"], SkipFinalSnapshot=True)
    return False


# Data group with its own KMS key and a data group endpoint.
def _create_data_group(props) -> str:
    return rds.create_data_group(
        DBClusterIdentifier=props["ClusterId"],
        DataGroupName=props["Name"],
        KmsKeyId=props["KmsKeyId"],
        EnableEndpoint=True,
        DataGroupEndpointName=props["EndpointName"],
        Tags=[{"Key": "tenant", "Value": props["Name"]}],
    )["DataGroup"]["DataGroupIdentifier"]


def _data_group(identifier: str) -> dict:
    return rds.describe_data_groups(DataGroupIdentifier=identifier)["DataGroups"][0]


def _data_group_ready(_props, identifier):
    group = _data_group(identifier)
    if group["Status"] == "create-failed":
        raise RuntimeError(f"data group {identifier} is create-failed")
    if group["Status"] != "active" or not group.get("Endpoint"):
        return None
    return {"DataGroupIdentifier": identifier, "Endpoint": group["Endpoint"]}


def _delete_data_group(_props, identifier) -> None:
    rds.delete_data_group(DataGroupIdentifier=identifier)


def _data_group_gone(_props, identifier) -> bool:
    try:
        group = _data_group(identifier)
    except ClientError as error:
        if _code(error) in MISSING:
            return True
        raise
    # Aurora accepts the delete of a data group that still holds databases, then keeps it active.
    if group["Status"] == "active":
        raise RuntimeError(f"data group {identifier} was not deleted; drop its databases first")
    return False


# Cognito user of a tenant, with a permanent password so the demonstration skips the first sign-in change.
def _create_user(props) -> str:
    username = props["Username"]
    cognito.admin_create_user(
        UserPoolId=props["UserPoolId"],
        Username=username,
        UserAttributes=[{"Name": "custom:tenant_id", "Value": props["Tenant"]}],
        MessageAction="SUPPRESS",
    )
    cognito.admin_set_user_password(
        UserPoolId=props["UserPoolId"],
        Username=username,
        Password=_secret(props["PasswordSecretArn"]),
        Permanent=True,
    )
    return username


def _delete_user(props, _resource_id) -> None:
    cognito.admin_delete_user(UserPoolId=props["UserPoolId"], Username=props["Username"])


CREATE = {
    "SubnetGroup": _create_subnet_group,
    "Cluster": _create_cluster,
    "DataGroup": _create_data_group,
    "User": _create_user,
}
DELETE = {
    "SubnetGroup": _delete_subnet_group,
    "Cluster": _delete_cluster,
    "DataGroup": _delete_data_group,
    "User": _delete_user,
}
READY = {"Cluster": _cluster_ready, "DataGroup": _data_group_ready}
GONE = {"Cluster": _cluster_gone, "DataGroup": _data_group_gone}
