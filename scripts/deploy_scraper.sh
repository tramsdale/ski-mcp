#!/bin/bash
# Build + deploy the scraper Lambda (container image, plain CloudFormation).
#
# Not `sam build`/`sam deploy`: SAM's own containerized image build has no
# network access to download Chromium in this environment. Instead we build
# with plain `docker build` (which does have network access), push to ECR
# ourselves, and deploy a CloudFormation stack that just wires up a Lambda
# pointing at the already-pushed image.
#
# Reads SNOW_USER/SNOW_PASS from .env.deploy (gitignored) so real
# credentials never land in a tracked file.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -f .env.deploy ]; then
  echo "Missing .env.deploy - copy .env.deploy.example and fill in your real credentials." >&2
  exit 1
fi
source .env.deploy

AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
AWS_REGION=eu-west-2
ECR_REPO="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com/ski-mcp-scraper"
CACHE_BUCKET="ski-mcp-cache-${AWS_ACCOUNT_ID}"

aws ecr describe-repositories --repository-names ski-mcp-scraper --region "$AWS_REGION" >/dev/null 2>&1 \
  || aws ecr create-repository --repository-name ski-mcp-scraper --region "$AWS_REGION" >/dev/null

# --provenance=false: Lambda's container-image support doesn't understand
# BuildKit's default OCI attestation/provenance manifests.
docker build --provenance=false -t ski-mcp-scraper -f scraper_lambda/Dockerfile .

aws ecr get-login-password --region "$AWS_REGION" \
  | docker login --username AWS --password-stdin "${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"

docker tag ski-mcp-scraper:latest "${ECR_REPO}:latest"
docker push "${ECR_REPO}:latest"

IMAGE_DIGEST=$(aws ecr describe-images --repository-name ski-mcp-scraper --region "$AWS_REGION" \
  --image-ids imageTag=latest --query 'imageDetails[0].imageDigest' --output text)

aws cloudformation deploy \
  --template-file template.yaml \
  --stack-name ski-mcp-scraper \
  --region "$AWS_REGION" \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides \
    "ImageUri=${ECR_REPO}@${IMAGE_DIGEST}" \
    "SnowUser=${SNOW_USER}" \
    "SnowPass=${SNOW_PASS}" \
    "CacheBucketName=${CACHE_BUCKET}"

aws cloudformation describe-stacks --stack-name ski-mcp-scraper --region "$AWS_REGION" \
  --query 'Stacks[0].Outputs'
