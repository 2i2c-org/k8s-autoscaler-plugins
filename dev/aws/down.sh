#!/usr/bin/env bash
# Delete the test cluster, then show resources that possibly remain.
set -euo pipefail
cd "$(dirname "$0")"

CLUSTER=k8s-autoscaler-plugins-e2e
REGION=us-west-2

eksctl delete cluster -f cluster.yaml --wait --disable-nodegroup-eviction
rm -f "$HOME/.kube/$CLUSTER.yaml"

echo "EKS clusters in $REGION:"
aws eks list-clusters --region "$REGION" --output text
echo "CloudFormation stacks for $CLUSTER that are not deleted:"
aws cloudformation list-stacks --region "$REGION" \
  --query "StackSummaries[?starts_with(StackName, 'eksctl-$CLUSTER') && StackStatus!='DELETE_COMPLETE'].[StackName,StackStatus]" \
  --output text
