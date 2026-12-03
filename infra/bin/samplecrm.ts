import { App } from 'aws-cdk-lib';
import { SampleCrmStack } from '../lib/samplecrm-stack.js';

const app = new App();
// Aurora PostgreSQL 19.0 with data groups exists only in the preview environment of us-east-2.
new SampleCrmStack(app, 'SampleCrm', { env: { account: process.env.CDK_DEFAULT_ACCOUNT, region: 'us-east-2' } });
