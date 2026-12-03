import { createHash } from 'node:crypto';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';
import { CfnOutput, CustomResource, Duration, RemovalPolicy, Stack, type StackProps } from 'aws-cdk-lib';
import { HttpApi, HttpMethod } from 'aws-cdk-lib/aws-apigatewayv2';
import { HttpJwtAuthorizer } from 'aws-cdk-lib/aws-apigatewayv2-authorizers';
import { HttpLambdaIntegration } from 'aws-cdk-lib/aws-apigatewayv2-integrations';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as kms from 'aws-cdk-lib/aws-kms';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as s3deploy from 'aws-cdk-lib/aws-s3-deployment';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';
import { Provider } from 'aws-cdk-lib/custom-resources';
import type { Construct } from 'constructs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const TENANTS = ['acme', 'globex', 'initech'];
// Cluster 1 holds the data groups; cluster 2 is the target of the move.
const CLUSTERS = ['samplecrm-1', 'samplecrm-2'];
const SUBNET_GROUP = 'samplecrm';
const ENGINE_VERSION = '19.0';
const OPS_FUNCTION = 'samplecrm-ops';

export class SampleCrmStack extends Stack {
  constructor(scope: Construct, id: string, props?: StackProps) {
    super(scope, id, props);

    // Network: the clusters and the functions that connect to them share isolated subnets.
    const vpc = new ec2.Vpc(this, 'Vpc', {
      maxAzs: 2,
      natGateways: 0,
      subnetConfiguration: [{ name: 'isolated', subnetType: ec2.SubnetType.PRIVATE_ISOLATED }],
    });
    vpc.addInterfaceEndpoint('SecretsManager', { service: ec2.InterfaceVpcEndpointAwsService.SECRETS_MANAGER });
    const appSg = new ec2.SecurityGroup(this, 'AppSg', { vpc, description: 'samplecrm Lambda functions' });
    const dbSg = new ec2.SecurityGroup(this, 'DbSg', {
      vpc,
      description: 'samplecrm Aurora clusters',
      allowAllOutbound: false,
    });
    dbSg.addIngressRule(appSg, ec2.Port.tcp(5432), 'PostgreSQL from the Lambda functions');

    const password = (id: string, description: string) =>
      new secretsmanager.Secret(this, id, {
        description,
        generateSecretString: { passwordLength: 24, excludePunctuation: true, requireEachIncludedType: true },
        removalPolicy: RemovalPolicy.DESTROY,
      });
    const adminSecret = password('AdminPassword', 'Password of the postgres admin user of the samplecrm clusters');
    const demoSecret = password('DemoPassword', 'Password of the samplecrm demonstration users');

    // Cognito: one user per tenant, identified by the immutable custom:tenant_id attribute.
    const userPool = new cognito.UserPool(this, 'Users', {
      userPoolName: 'samplecrm',
      selfSignUpEnabled: false,
      signInAliases: { username: true },
      customAttributes: { tenant_id: new cognito.StringAttribute({ mutable: false, minLen: 1, maxLen: 36 }) },
      passwordPolicy: { minLength: 12, requireSymbols: false },
      removalPolicy: RemovalPolicy.DESTROY,
    });
    const domain = userPool.addDomain('Domain', {
      cognitoDomain: {
        domainPrefix: `samplecrm-${createHash('sha256').update(this.account).digest('hex').slice(0, 12)}`,
      },
      managedLoginVersion: cognito.ManagedLoginVersion.NEWER_MANAGED_LOGIN,
    });

    // Custom resources of the RDS preview environment (subnet group, clusters, data groups) and the demo users.
    const previewRole = new iam.Role(this, 'PreviewRole', {
      assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com'),
      managedPolicies: [iam.ManagedPolicy.fromAwsManagedPolicyName('service-role/AWSLambdaBasicExecutionRole')],
    });
    previewRole.addToPolicy(
      new iam.PolicyStatement({
        actions: [
          'rds:CreateDBSubnetGroup',
          'rds:DeleteDBSubnetGroup',
          'rds:CreateDBCluster',
          'rds:DescribeDBClusters',
          'rds:DeleteDBCluster',
          'rds:CreateDBInstance',
          'rds:DescribeDBInstances',
          'rds:DeleteDBInstance',
          'rds:CreateDataGroup',
          'rds:DescribeDataGroups',
          'rds:DeleteDataGroup',
          'rds:AddTagsToResource',
          'rds:AddTagsToDataGroup',
        ],
        resources: ['*'],
      }),
    );
    // The preview environment reads the subnets and security groups with the credentials of the caller.
    previewRole.addToPolicy(new iam.PolicyStatement({ actions: ['ec2:Describe*'], resources: ['*'] }));
    // The first CreateDBCluster of an account creates AWSServiceRoleForRDSPreview with the caller credentials.
    previewRole.addToPolicy(
      new iam.PolicyStatement({
        actions: ['iam:CreateServiceLinkedRole'],
        resources: ['*'],
        conditions: { StringEquals: { 'iam:AWSServiceName': ['rds.amazonaws.com', 'rds-preview.amazonaws.com'] } },
      }),
    );
    adminSecret.grantRead(previewRole);
    demoSecret.grantRead(previewRole);
    userPool.grant(
      previewRole,
      'cognito-idp:AdminCreateUser',
      'cognito-idp:AdminSetUserPassword',
      'cognito-idp:AdminDeleteUser',
    );
    const previewCode = lambda.Code.fromAsset(path.join(ROOT, 'build', 'custom-resources'));
    const previewFunction = (id: string, handler: string) =>
      new lambda.Function(this, id, {
        runtime: lambda.Runtime.PYTHON_3_15,
        architecture: lambda.Architecture.ARM_64,
        code: previewCode,
        handler,
        role: previewRole,
        timeout: Duration.minutes(1),
        environment: { AWS_ENDPOINT_URL_RDS: `https://rds-preview.${this.region}.amazonaws.com` },
      });
    const preview = new Provider(this, 'PreviewProvider', {
      onEventHandler: previewFunction('PreviewOnEvent', 'handler.on_event'),
      isCompleteHandler: previewFunction('PreviewIsComplete', 'handler.is_complete'),
      queryInterval: Duration.seconds(30),
      totalTimeout: Duration.hours(2),
    });
    const previewResource = (id: string, resourceType: string, properties: Record<string, unknown>) =>
      new CustomResource(this, id, { serviceToken: preview.serviceToken, resourceType, properties });

    const subnetGroup = previewResource('SubnetGroup', 'Custom::PreviewDbSubnetGroup', {
      Kind: 'SubnetGroup',
      Name: SUBNET_GROUP,
      SubnetIds: vpc.isolatedSubnets.map((subnet) => subnet.subnetId),
    });
    const clusters = CLUSTERS.map((clusterId) =>
      previewResource(`Cluster-${clusterId}`, 'Custom::PreviewDbCluster', {
        Kind: 'Cluster',
        ClusterId: clusterId,
        EngineVersion: ENGINE_VERSION,
        AdminSecretArn: adminSecret.secretArn,
        SubnetGroupName: subnetGroup.ref,
        SecurityGroupId: dbSg.securityGroupId,
      }),
    );

    // Functions in the VPC share the backend package: the CRM API, the SQL provisioner and the operator actions.
    const backendCode = lambda.Code.fromAsset(path.join(ROOT, 'build', 'backend'));
    const vpcFunction = (id: string, handler: string, options: Partial<lambda.FunctionProps>) =>
      new lambda.Function(this, id, {
        runtime: lambda.Runtime.PYTHON_3_15,
        architecture: lambda.Architecture.ARM_64,
        code: backendCode,
        handler,
        vpc,
        vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_ISOLATED },
        securityGroups: [appSg],
        memorySize: 256,
        ...options,
      });
    const provisionFunction = vpcFunction('ProvisionFunction', 'provision.handler', {
      timeout: Duration.minutes(15),
    });
    adminSecret.grantRead(provisionFunction);
    const sql = new Provider(this, 'SqlProvider', { onEventHandler: provisionFunction });

    const tenants: Record<string, { host: string; database: string; user: string; secret: string }> = {};
    const tenantSecrets: secretsmanager.Secret[] = [];
    const keys = TENANTS.map(
      (tenant) =>
        new kms.Key(this, `Key-${tenant}`, {
          alias: `samplecrm/${tenant}`,
          description: `KMS key of the ${tenant} data group`,
          enableKeyRotation: true,
          pendingWindow: Duration.days(7),
          removalPolicy: RemovalPolicy.DESTROY,
        }),
    );
    grantDataGroupKeys(previewRole, keys, this.region);
    let previous: CustomResource | undefined;
    for (const [i, tenant] of TENANTS.entries()) {
      const key = keys[i];
      const dataGroup = previewResource(`DataGroup-${tenant}`, 'Custom::PreviewDataGroup', {
        Kind: 'DataGroup',
        ClusterId: clusters[0].ref,
        Name: tenant,
        KmsKeyId: key.keyArn,
        EndpointName: `samplecrm-${tenant}`,
      });
      // One data group at a time: Aurora creates a data group only while the cluster is available.
      if (previous) dataGroup.node.addDependency(previous);
      previous = dataGroup;

      const secret = password(`AppPassword-${tenant}`, `Password of the ${tenant}_app role`);
      secret.grantRead(provisionFunction);
      tenantSecrets.push(secret);
      const host = dataGroup.getAttString('Endpoint');
      new CustomResource(this, `Database-${tenant}`, {
        serviceToken: sql.serviceToken,
        resourceType: 'Custom::TenantDatabase',
        properties: {
          Tenant: tenant,
          Host: host,
          AdminSecretArn: adminSecret.secretArn,
          TenantSecretArn: secret.secretArn,
        },
      });
      tenants[tenant] = { host, database: `crm_${tenant}`, user: `${tenant}_app`, secret: secret.secretArn };
    }

    const apiFunction = vpcFunction('ApiFunction', 'api.handler', {
      timeout: Duration.seconds(25),
      environment: { TENANTS: this.toJsonString(tenants) },
    });
    const opsFunction = vpcFunction('OpsFunction', 'ops.handler', {
      functionName: OPS_FUNCTION,
      timeout: Duration.minutes(15),
      memorySize: 512,
      // The load generator runs once per invocation; a retry would start a second load.
      retryAttempts: 0,
      environment: {
        ADMIN_SECRET_ARN: adminSecret.secretArn,
        CLUSTERS: this.toJsonString(
          Object.fromEntries(CLUSTERS.map((clusterId, i) => [clusterId, clusters[i].getAttString('Endpoint')])),
        ),
        TENANTS: this.toJsonString(tenants),
      },
    });
    adminSecret.grantRead(opsFunction);
    for (const secret of tenantSecrets) {
      secret.grantRead(apiFunction);
      secret.grantRead(opsFunction);
    }

    // Frontend: S3 bucket behind CloudFront, with the API on the same origin under /api/*.
    const api = new HttpApi(this, 'Api', { apiName: 'samplecrm' });
    const bucket = new s3.Bucket(this, 'Site', {
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      enforceSSL: true,
      removalPolicy: RemovalPolicy.DESTROY,
      autoDeleteObjects: true,
    });
    const distribution = new cloudfront.Distribution(this, 'Cdn', {
      defaultRootObject: 'index.html',
      defaultBehavior: {
        origin: origins.S3BucketOrigin.withOriginAccessControl(bucket),
        viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
      },
      additionalBehaviors: {
        '/api/*': {
          origin: new origins.HttpOrigin(`${api.apiId}.execute-api.${this.region}.amazonaws.com`),
          viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.HTTPS_ONLY,
          allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
          cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
          originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
        },
      },
    });
    const site = `https://${distribution.distributionDomainName}/`;
    const client = userPool.addClient('Web', {
      generateSecret: false,
      oAuth: {
        flows: { authorizationCodeGrant: true },
        scopes: [cognito.OAuthScope.OPENID, cognito.OAuthScope.PROFILE],
        callbackUrls: [site],
        logoutUrls: [site],
      },
      supportedIdentityProviders: [cognito.UserPoolClientIdentityProvider.COGNITO],
    });
    // The newer managed login shows the sign-in page only for app clients that have a branding style.
    new cognito.CfnManagedLoginBranding(this, 'LoginBranding', {
      userPoolId: userPool.userPoolId,
      clientId: client.userPoolClientId,
      useCognitoProvidedValues: true,
    }).node.addDependency(domain);
    for (const tenant of TENANTS) {
      previewResource(`User-${tenant}`, 'Custom::DemoUser', {
        Kind: 'User',
        UserPoolId: userPool.userPoolId,
        Username: tenant,
        Tenant: tenant,
        PasswordSecretArn: demoSecret.secretArn,
      });
    }

    const issuer = `https://cognito-idp.${this.region}.amazonaws.com/${userPool.userPoolId}`;
    const authorizer = new HttpJwtAuthorizer('Cognito', issuer, { jwtAudience: [client.userPoolClientId] });
    const integration = new HttpLambdaIntegration('Contacts', apiFunction);
    api.addRoutes({ path: '/api/contacts', methods: [HttpMethod.GET, HttpMethod.POST], integration, authorizer });
    api.addRoutes({ path: '/api/contacts/{id}', methods: [HttpMethod.PUT, HttpMethod.DELETE], integration, authorizer });

    new s3deploy.BucketDeployment(this, 'SiteFiles', {
      destinationBucket: bucket,
      sources: [
        s3deploy.Source.asset(path.join(ROOT, 'frontend', 'dist')),
        s3deploy.Source.jsonData('config.json', {
          authority: issuer,
          clientId: client.userPoolClientId,
          loginDomain: domain.baseUrl(),
        }),
      ],
      distribution,
      distributionPaths: ['/*'],
    });

    new CfnOutput(this, 'SiteUrl', { value: site });
    new CfnOutput(this, 'DemoPasswordSecretArn', { value: demoSecret.secretArn });
    new CfnOutput(this, 'DbSecurityGroupId', { value: dbSg.securityGroupId });
    new CfnOutput(this, 'OpsFunctionName', { value: opsFunction.functionName });
  }
}

/**
 * KMS permissions of "Encrypting data groups in Amazon Aurora": describe and decrypt through Aurora,
 * and grants limited to the operations Aurora needs. The condition accepts the RDS service of the
 * regular environment and of the preview environment, because the guide names only the first.
 */
function grantDataGroupKeys(role: iam.Role, keys: kms.Key[], region: string): void {
  const resources = keys.map((key) => key.keyArn);
  const viaService = [`rds.${region}.amazonaws.com`, `rds-preview.${region}.amazonaws.com`];
  role.addToPolicy(
    new iam.PolicyStatement({
      sid: 'AllowDescribeAndDecryptDataGroupKeyThroughAurora',
      actions: ['kms:DescribeKey', 'kms:Decrypt'],
      resources,
      conditions: { StringEquals: { 'kms:ViaService': viaService } },
    }),
  );
  role.addToPolicy(
    new iam.PolicyStatement({
      sid: 'AllowDataGroupGrantsThroughAurora',
      actions: ['kms:CreateGrant'],
      resources,
      conditions: {
        StringEquals: { 'kms:ViaService': viaService, 'kms:GrantConstraintType': 'EncryptionContextSubset' },
        StringLike: { 'kms:EncryptionContext:aws:rds:dg-id': 'dg-*' },
        'ForAllValues:StringEquals': {
          'kms:GrantOperations': ['Encrypt', 'Decrypt', 'GenerateDataKey', 'DescribeKey', 'CreateGrant'],
        },
      },
    }),
  );
}
