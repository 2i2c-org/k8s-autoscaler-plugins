#!/usr/bin/env bash
# Create the test cluster and install the CRD. This creates resources that cost money.
set -euo pipefail
cd "$(dirname "$0")"

CLUSTER=k8s-autoscaler-plugins-e2e
REGION=us-west-2
KUBECONFIG_FILE="$HOME/.kube/$CLUSTER.yaml"

aws sts get-caller-identity --query Account --output text >/dev/null
read -r -p "Create EKS cluster '$CLUSTER' in $REGION? This costs money. Type 'yes': " answer
[ "$answer" = "yes" ] || { echo "Stopped."; exit 1; }

eksctl create cluster -f cluster.yaml
# Use a separate kubeconfig, so that no command goes to a different cluster by accident
aws eks update-kubeconfig --region "$REGION" --name "$CLUSTER" --kubeconfig "$KUBECONFIG_FILE" --alias e2e
kubectl --kubeconfig "$KUBECONFIG_FILE" apply -f ../../helm-charts/k8s_autoscaler_plugins/crds/nodepool_allocation_target.yaml
echo "Cluster is ready. In each terminal, run: export KUBECONFIG=$KUBECONFIG_FILE"
echo "Run ./down.sh when you are done."
