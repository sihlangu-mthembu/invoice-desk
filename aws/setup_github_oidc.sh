#!/usr/bin/env bash
# Lets GitHub Actions in sihlangu-mthembu/invoice-desk call Amazon Bedrock without any stored AWS keys.
# It creates (once) GitHub's OpenID Connect identity provider and an IAM role that only this repo can assume,
# allowed only to invoke Bedrock models. Run in AWS CloudShell:  bash invoice-desk/aws/setup_github_oidc.sh
set -euo pipefail
REPO="sihlangu-mthembu/invoice-desk"
# GitHub now puts owner and repo IDs in the token subject: repo:owner@ID/name@ID:ref:... Accept both forms.
REPO_WITH_IDS="sihlangu-mthembu@214540732/invoice-desk@1483895629"
ROLE=invoice-desk-github
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
PROVIDER="arn:aws:iam::$ACCOUNT:oidc-provider/token.actions.githubusercontent.com"

if ! aws iam get-open-id-connect-provider --open-id-connect-provider-arn "$PROVIDER" >/dev/null 2>&1; then
  aws iam create-open-id-connect-provider --url https://token.actions.githubusercontent.com \
    --client-id-list sts.amazonaws.com --thumbprint-list 6938fd4d98bab03faadb97b34396831e3780aea1 >/dev/null
  echo "Created GitHub OIDC provider"
fi

cat > /tmp/trust.json <<JSON
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Federated": "$PROVIDER"},
  "Action": "sts:AssumeRoleWithWebIdentity",
  "Condition": {"StringEquals": {"token.actions.githubusercontent.com:aud": "sts.amazonaws.com"},
                "StringLike": {"token.actions.githubusercontent.com:sub": ["repo:$REPO:*", "repo:$REPO_WITH_IDS:*"]}}}]}
JSON
cat > /tmp/policy.json <<'JSON'
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow",
  "Action": ["bedrock:InvokeModel", "bedrock:Converse", "bedrock:InvokeModelWithResponseStream", "bedrock:ConverseStream"],
  "Resource": "*"}]}
JSON
if aws iam get-role --role-name "$ROLE" >/dev/null 2>&1; then
  aws iam update-assume-role-policy --role-name "$ROLE" --policy-document file:///tmp/trust.json
else
  aws iam create-role --role-name "$ROLE" --assume-role-policy-document file:///tmp/trust.json \
    --description "GitHub Actions for $REPO: Bedrock only" >/dev/null
fi
aws iam put-role-policy --role-name "$ROLE" --policy-name bedrock-invoke-only --policy-document file:///tmp/policy.json

echo "Trust policy updated."
echo "Testing that this account can call a Bedrock model ..."
aws bedrock-runtime converse --region eu-north-1 --model-id eu.amazon.nova-lite-v1:0 \
  --messages '[{"role":"user","content":[{"text":"Reply with the word OK"}]}]' \
  --query 'output.message.content[0].text' --output text || echo "Bedrock test failed: send a screenshot"
echo "DONE. Role for GitHub Actions: arn:aws:iam::$ACCOUNT:role/$ROLE"
