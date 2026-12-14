# AWS provider: setup and smoke test

This page tells you how to:

- Configure the operator for Amazon EKS managed node groups.
- Do a manual smoke test of the AWS provider on a small EKS cluster.

## Configuration

The AWS provider changes the minimum size of EKS managed node groups. It does not support self-managed node groups or Karpenter.

Set these environment variables:

| Variable                                | Value                                                                                   |
| --------------------------------------- | --------------------------------------------------------------------------------------- |
| `K8S_AUTOSCALER_PLUGINS_CLOUD_PROVIDER` | `AWS`                                                                                   |
| `AWS_EKS_CLUSTER`                       | The name of the EKS cluster                                                             |
| `AWS_REGION`                            | The region of the EKS cluster. You can also use `AWS_DEFAULT_REGION` or an AWS profile. |

The operator gets AWS credentials from the default boto3 credential chain. Thus, IRSA, EKS Pod Identity, environment variables and AWS profiles all work.

The operator stops at startup if `AWS_EKS_CLUSTER` or the region is not set.

In an `npat` object, use the label `eks.amazonaws.com/nodegroup` in `nodepoolSelector`:

```yaml
spec:
  nodepoolSelector: eks.amazonaws.com/nodegroup=<node group name>
```

### Behavior

- When the target minimum increases, the operator also increases `desiredSize` to the new minimum. EKS does not accept `desiredSize` less than `minSize`.
- When the target minimum decreases, the operator does not change `desiredSize`. The cluster autoscaler removes the nodes that are not necessary. Without a cluster autoscaler, the nodes stay.
- If the target minimum is more than `maxSize`, the operator logs an error and does not change the node group.
- If another update of the node group is in progress, the operator tries again later.

### IAM policy

The operator needs the permissions in [`iam-policy.json`](iam-policy.json). Before you use the policy, replace `REGION`, `ACCOUNT_ID` and `CLUSTER_NAME`.

### Deploy with Helm and IRSA

1. Create an IAM role with the policy and a trust policy for the service account of the operator. Use the OIDC provider of the cluster. Example with eksctl:

   ```bash
   eksctl create iamserviceaccount \
     --cluster <cluster> --region <region> \
     --namespace <namespace> --name <service account name> \
     --attach-policy-arn <policy ARN> \
     --role-only --role-name k8s-autoscaler-plugins --approve
   ```

1. Add the role and the environment variables to the Helm values:

   ```yaml
   serviceAccount:
     annotations:
       eks.amazonaws.com/role-arn: arn:aws:iam::<account ID>:role/k8s-autoscaler-plugins
   extraEnv:
     - name: K8S_AUTOSCALER_PLUGINS_CLOUD_PROVIDER
       value: AWS
     - name: AWS_EKS_CLUSTER
       value: <cluster>
     - name: AWS_REGION
       value: <region>
   ```

> [!note]
> The chart puts the service account in the namespace `{{ .Release.Name }}`. Thus, use the same value for the release name and the namespace.

## Smoke test

The smoke test makes a small EKS cluster, runs the operator on your computer, and then deletes the cluster.

### Cost

The cluster costs money. Approximate prices in us-west-2 (check the current prices):

| Item                                                                                                  | Cost                                                            |
| ----------------------------------------------------------------------------------------------------- | --------------------------------------------------------------- |
| EKS control plane                                                                                     | $0.10/h                                                         |
| One `t3.small` spot node, with its public IPv4 address and disk. Only while the minimum is 1 or more. | Approximately $0.02/h                                           |
| Cluster creation and deletion                                                                         | Approximately 15 to 20 minutes each. AWS charges for this time. |

A test session of 2 hours costs less than $0.50.

The cluster has no NAT gateway and no node that is always on. The cluster costs $0.10/h when you do not use it. **Always run `down.sh` after the test.**

### Prerequisites

- An AWS account. Set a budget alert (for example $10) in AWS Budgets before the first test.
- AWS credentials with permission to create EKS clusters, VPCs, IAM roles and CloudFormation stacks. Example: an administrator role in a sandbox account.
- `eksctl`, `aws` and `kubectl`. On macOS: `brew install eksctl awscli kubectl`.
- The development environment of this repository: `hatch env create dev`. This environment includes the `aws` extra and `botocore[crt]`. boto3 needs `botocore[crt]` to use credentials from `aws login`.
- If you use `aws login` or another AWS profile, set `AWS_PROFILE` in each terminal before you start.

### Procedure

1. Create the cluster. The script asks for confirmation.

   ```bash
   dev/aws/up.sh
   ```

   The script writes a separate kubeconfig to `~/.kube/k8s-autoscaler-plugins-e2e.yaml` and installs the CRD.

1. In each terminal that you use for the test, use the separate kubeconfig. Then `kubectl` and the operator cannot send commands to a different cluster by accident.

   ```bash
   export KUBECONFIG=~/.kube/k8s-autoscaler-plugins-e2e.yaml
   ```

1. Start the operator on your computer:

   ```bash
   K8S_AUTOSCALER_PLUGINS_CLOUD_PROVIDER=AWS \
   AWS_EKS_CLUSTER=k8s-autoscaler-plugins-e2e \
   AWS_REGION=us-west-2 \
   hatch run dev:kopf run -A src/k8s_autoscaler_plugins/operator.py --verbose
   ```

1. In a different terminal, apply the test `npat`:

   ```bash
   kubectl apply -f dev/aws/npat.yaml
   ```

1. Make sure that the minimum size is 1:

   ```bash
   aws eks describe-nodegroup --region us-west-2 \
     --cluster-name k8s-autoscaler-plugins-e2e --nodegroup-name test-pool \
     --query nodegroup.scalingConfig
   ```

   Expected result: `minSize` is 1 and `desiredSize` is 1. After approximately 2 minutes, a node is in `kubectl get nodes`. The state in `kubectl get npat` changes to `READY`.

1. Set the minimum to 3. This is more than `maxSize`:

   ```bash
   kubectl patch npat aws-test-npat --type merge \
     -p '{"spec": {"plugins": {"always_on": {"minimum": 3}}}}'
   ```

   Expected result: the operator log shows `exceeds maximum node count`. The node group does not change.

1. Delete the `npat`:

   ```bash
   kubectl delete npat aws-test-npat
   ```

   Expected result: `minSize` is 0. `desiredSize` stays at 1, because the cluster has no cluster autoscaler.

1. Stop the operator. Delete the cluster:

   ```bash
   dev/aws/down.sh
   ```

   Make sure that the script shows no clusters and no stacks.

### If `down.sh` fails

- Run `down.sh` again.
- In the AWS console, delete the CloudFormation stacks that start with `eksctl-k8s-autoscaler-plugins-e2e`. Delete the node group stack first, then the cluster stack.
