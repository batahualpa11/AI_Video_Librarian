import os

import aws_cdk as cdk
from aws_cdk import aws_ec2 as ec2, aws_iam as iam, aws_s3 as s3, aws_secretsmanager as sm
from constructs import Construct


class BackupServiceStack(cdk.Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs):
        super().__init__(scope, construct_id, **kwargs)

        vpc = ec2.Vpc.from_lookup(self, "Vpc", vpc_id="vpc-e7469f9c")

        lucid_secret = sm.Secret(
            self, "LucidSecret",
            secret_name="backup-service/lucid2",
            secret_object_value={
                "username": cdk.SecretValue.unsafe_plain_text(os.environ["LUCID_USERNAME"]),
                "password": cdk.SecretValue.unsafe_plain_text(os.environ["LUCID_PASSWORD"]),
            },
        )

        # New secret for Dropbox credentials
        dropbox_secret = sm.Secret(
            self, "DropboxSecret",
            secret_name="backup-service/dropbox",
            secret_object_value={
                "client_id": cdk.SecretValue.unsafe_plain_text(os.environ["DROPBOX_CLIENT_ID"]),
                "client_secret": cdk.SecretValue.unsafe_plain_text(os.environ["DROPBOX_CLIENT_SECRET"]),
                "token": cdk.SecretValue.unsafe_plain_text(os.environ["DROPBOX_TOKEN"]),
            },
        )

        # CI/CD deploys go over AWS Systems Manager (no inbound needed for those).
        # SSH ingress is allowed only from the internal/corporate subnets below
        # for interactive access; the default allow-all egress is kept so the SSM
        # agent can reach the SSM, S3 and Secrets Manager endpoints.
        sg = ec2.SecurityGroup(self, "Sg", vpc=vpc, description="backup-service")
        for cidr in ["10.199.240.0/20", "10.197.240.0/20", "10.195.240.0/20", "10.193.240.0/20"]:
            sg.add_ingress_rule(ec2.Peer.ipv4(cidr), ec2.Port.tcp(22), "internal SSH")
            # nginx on this instance serves media/thumbnails directly from the
            # LucidLink mount (see the nginx userdata below and src/fs.py for
            # thumbnail generation). api-service can't do this itself -- it
            # deploys to ECS, a separate host with no access to this instance's
            # FUSE mount -- so the archive host has to serve its own bytes.
            sg.add_ingress_rule(ec2.Peer.ipv4(cidr), ec2.Port.tcp(80), "internal HTTP (media/thumbnails)")

        # Define the content of lucid2-start.sh script
        lucid2_start_script_content = f"""#!/bin/bash
SECRET=$(aws secretsmanager get-secret-value --secret-id {lucid_secret.secret_name} --region {self.region} --query SecretString --output text)
export LUCID_USERNAME=$(echo $SECRET | jq -r .username)
export LUCID_PASSWORD=$(echo $SECRET | jq -r .password)
exec lucid2 daemon --fs video.nyp-lucidlink --user $LUCID_USERNAME --password $LUCID_PASSWORD --mount-point /home/ec2-user/fileshare
"""

        # Define the content of setup_dropbox_remote.sh script
        setup_dropbox_remote_script_content = f"""#!/bin/bash

# --- CONFIGURATION VARIABLES ---
REMOTE_NAME="nyp_dropbox"

# Fetch Dropbox credentials from Secrets Manager
DROPBOX_SECRET=$(aws secretsmanager get-secret-value --secret-id {dropbox_secret.secret_name} --region {self.region} --query SecretString --output text)
CLIENT_ID=$(echo $DROPBOX_SECRET | jq -r .client_id)
CLIENT_SECRET=$(echo $DROPBOX_SECRET | jq -r .client_secret)
TOKEN_JSON=$(echo $DROPBOX_SECRET | jq -r .token)

# Ensure the rclone config directory exists and is owned by ec2-user
mkdir -p "/home/ec2-user/.config/rclone"
chown -R ec2-user:ec2-user "/home/ec2-user/.config"

# Append the configuration to the rclone.conf file
cat << EOF >> "/home/ec2-user/.config/rclone/rclone.conf"

[$REMOTE_NAME]
type = dropbox
client_id = $CLIENT_ID
client_secret = $CLIENT_SECRET
token = $TOKEN_JSON

EOF

echo "--------------------------------------------------"
echo "Success! Rclone remote '$REMOTE_NAME' has been created."
echo "Testing connection..."
echo "--------------------------------------------------"

# Test the connection by listing the top-level directories
sudo -u ec2-user rclone lsd $REMOTE_NAME:nyp_video_backup
"""

        # Define the content of the systemd service file
        lucid2_service_content = """[Unit]
Description=LucidLink Filespace Daemon
After=network-online.target
Wants=network-online.target

[Service]
User=ec2-user
ExecStart=/usr/local/bin/lucid2-start.sh
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
"""

        # nginx serves the LucidLink mount and the backup-service's thumbnail
        # cache directly as static files -- api-service can't do this itself
        # (it runs on ECS, a separate host with no access to this instance's
        # FUSE mount). Runs as ec2-user (instead of the default nginx user) so
        # it can read files owned by ec2-user under both directories without
        # loosening their permissions.
        nginx_conf_content = """server {
    listen 80 default_server;
    server_name _;

    # The UI builds media URLs by appending the archive's ABSOLUTE path
    # (as returned by fs/ls) to its media base URL, so the location prefix
    # must include the fileshare root -- a bare "location /media/" made the
    # alias double the prefix (/home/ec2-user/fileshare/home/ec2-user/...)
    # and every media request 404'd.
    location /media/home/ec2-user/fileshare/ {
        alias /home/ec2-user/fileshare/;
    }

    location /thumbnails/ {
        alias /home/ec2-user/backup-service/thumbnails/;
    }
}
"""

        userdata = ec2.UserData.for_linux()
        userdata.add_commands(
            "dnf install -y fuse3 wget unzip jq cronie nginx", # Added cronie, nginx
            "wget https://www.lucidlink.com/download/latest/lin64-rpm/stable/ -O /tmp/lucidinstaller.rpm",
            "dnf install -y /tmp/lucidinstaller.rpm",
            "wget https://downloads.rclone.org/rclone-current-linux-amd64.zip -O /tmp/rclone.zip",
            "sudo systemctl enable crond.service", # Enable crond
            "sudo systemctl start crond.service",   # Start crond
            "sudo timedatectl set-timezone America/New_York", # Set timezone
            "unzip /tmp/rclone.zip -d /tmp/rclone",
            "cp /tmp/rclone/rclone-*-linux-amd64/rclone /usr/local/bin/",
            "mkdir -p /home/ec2-user/fileshare",
            "chown ec2-user:ec2-user /home/ec2-user/fileshare",

            # Static ffmpeg build for thumbnail generation (src/fs.py) -- AL2023's
            # own repos don't ship ffmpeg (patent-encumbered codecs), so pull a
            # prebuilt static binary rather than compiling from source.
            "wget https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz -O /tmp/ffmpeg.tar.xz",
            "mkdir -p /tmp/ffmpeg-extract",
            "tar xf /tmp/ffmpeg.tar.xz -C /tmp/ffmpeg-extract --strip-components=1",
            "cp /tmp/ffmpeg-extract/ffmpeg /usr/local/bin/ffmpeg",
            "chmod +x /usr/local/bin/ffmpeg",

            # nginx: media + thumbnails over HTTP
            f"""cat > /etc/nginx/conf.d/archive.conf << 'EOF'
{nginx_conf_content}EOF""",
            "sed -i 's/^user nginx;/user ec2-user;/' /etc/nginx/nginx.conf",
            # AL2023's nginx package embeds its own default site directly in
            # nginx.conf (server_name "_", listening on both 0.0.0.0:80 AND
            # [::]:80) rather than as a separate conf.d file. It collides with
            # archive.conf's server_name "_" and, since archive.conf only
            # listens on IPv4, IPv6 requests on port 80 go to the stock site
            # with no ambiguity at all (confirmed in production: curl over
            # IPv6 loopback got the "Welcome to nginx" page).
            "sed -i '/^    server {$/,/^    }$/d' /etc/nginx/nginx.conf",
            "systemctl enable nginx",
            "systemctl start nginx",

            # Create and execute setup_dropbox_remote.sh
            f"""cat > /home/ec2-user/setup_dropbox_remote.sh << 'SCRIPT'
{setup_dropbox_remote_script_content}SCRIPT""",
            "chmod +x /home/ec2-user/setup_dropbox_remote.sh",
            "chown ec2-user:ec2-user /home/ec2-user/setup_dropbox_remote.sh",
            "/home/ec2-user/setup_dropbox_remote.sh",

            # Create lucid2-start.sh
            f"""cat > /usr/local/bin/lucid2-start.sh << 'SCRIPT'
{lucid2_start_script_content}SCRIPT""",
            "chmod +x /usr/local/bin/lucid2-start.sh",

            # Create systemd service file
            f"""cat > /etc/systemd/system/lucid2.service << 'EOF'
{lucid2_service_content}EOF""",
            "systemctl daemon-reload",
            "systemctl enable lucid2",
            "systemctl start lucid2",

            # Add cron job for rclone backup
            """(crontab -l 2>/dev/null; echo "0 6 * * * /usr/local/bin/rclone copy /home/ec2-user/fileshare/ nyp_dropbox:nyp_video_backup --max-age 1d >> /home/ec2-user/backup.log 2>&1") | crontab -u ec2-user -""",
        )

        # (subnet_id, availability_zone, route_table_id). Supplying the route
        # table id avoids the "No routeTableId was provided" warning that CDK
        # emits when a subnet is imported without it.
        subnets = [
            ("subnet-c0dbdca4", "us-east-1b", "rtb-7b509207"),
            ("subnet-3b3b6766", "us-east-1a", "rtb-1f4d8f63"),
            ("subnet-7671903c", "us-east-1d", "rtb-435e9c3f"),
        ]

        subnet = ec2.Subnet.from_subnet_attributes(
            self, "Subnet",
            subnet_id=subnets[0][0],
            availability_zone=subnets[0][1],
            route_table_id=subnets[0][2],
        )

        instance = ec2.Instance(
            self, "Instance",
            instance_type=ec2.InstanceType("t3a.xlarge"),
            machine_image=ec2.MachineImage.latest_amazon_linux2023(
                cpu_type=ec2.AmazonLinuxCpuType.X86_64
            ),
            vpc=vpc,
            vpc_subnets=ec2.SubnetSelection(subnets=[subnet]),
            security_group=sg,
            user_data=userdata,
            key_pair=ec2.KeyPair.from_key_pair_name(self, "KeyPair", "nyp.dev.ds"),
            block_devices=[
                ec2.BlockDevice(
                    device_name="/dev/xvda",
                    volume=ec2.BlockDeviceVolume.ebs(30, volume_type=ec2.EbsDeviceVolumeType.GP3),
                ),
            ],
        )

        # --- Always associate the instance with the same Elastic IP ---
        # An Elastic IP is its own resource, independent of the instance's
        # lifecycle, so whenever CDK replaces the EC2 instance the EIP is
        # re-associated with the new instance and the public address is unchanged.
        #
        # To keep the SAME address even across full stack teardown/recreation,
        # set EIP_ALLOCATION_ID to a pre-allocated Elastic IP; the stack then
        # imports and associates it instead of allocating a new one. If it is not
        # set, the stack allocates a retained EIP to bootstrap one — capture its
        # AllocationId from the stack output and feed it back via the env var so
        # future deploys always reuse that same address.
        eip_allocation_id = os.environ.get("EIP_ALLOCATION_ID")
        if not eip_allocation_id:
            eip = ec2.CfnEIP(self, "InstanceEip", domain="vpc")
            eip.apply_removal_policy(cdk.RemovalPolicy.RETAIN)
            eip_allocation_id = eip.attr_allocation_id
            cdk.CfnOutput(self, "InstanceEipAllocationId", value=eip_allocation_id)

        ec2.CfnEIPAssociation(
            self, "InstanceEipAssociation",
            allocation_id=eip_allocation_id,
            instance_id=instance.instance_id,
        )

        cdk.CfnOutput(self, "InstanceEipAllocationIdInUse", value=eip_allocation_id)

        # Allow the instance to be managed by SSM (Session Manager + Run Command).
        # The SSM agent ships with Amazon Linux 2023; this policy lets it register.
        instance.role.add_managed_policy(
            iam.ManagedPolicy.from_aws_managed_policy_name("AmazonSSMManagedInstanceCore")
        )

        # S3 bucket the CI/CD workflow uploads deploy artifacts to (code tarball
        # + app.env); the instance pulls them during the SSM Run Command. Old
        # artifacts expire automatically so secrets in app.env do not linger.
        deploy_bucket = s3.Bucket(
            self, "DeployArtifacts",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            removal_policy=cdk.RemovalPolicy.DESTROY,
            auto_delete_objects=True,
            lifecycle_rules=[s3.LifecycleRule(expiration=cdk.Duration.days(7))],
        )
        deploy_bucket.grant_read(instance.role)

        cdk.CfnOutput(self, "InstanceId", value=instance.instance_id)
        cdk.CfnOutput(self, "DeployArtifactsBucket", value=deploy_bucket.bucket_name)

        lucid_secret.grant_read(instance.role)
        dropbox_secret.grant_read(instance.role) # Grant read permissions for the new secret

        # --- SQS permissions for the backup service (src/main.py) ---
        # The publisher sends to SQS_PUB_QUEUE and the listener receives/deletes
        # from SQS_SUB_QUEUE. Scope the policy to those queue ARNs (least
        # privilege) rather than granting sqs:* on "*". The ARNs are optional:
        # each grant is only added when its env var is set, so `cdk deploy`
        # still works for infra-only changes that don't touch SQS.
        pub_queue_arn = os.environ.get("SQS_PUB_QUEUE_ARN")
        sub_queue_arn = os.environ.get("SQS_SUB_QUEUE_ARN")

        # Publisher: send messages to the outbound queue.
        if pub_queue_arn:
            instance.role.add_to_principal_policy(
                iam.PolicyStatement(
                    effect=iam.Effect.ALLOW,
                    actions=[
                        "sqs:SendMessage",
                        "sqs:GetQueueUrl",
                        "sqs:GetQueueAttributes",
                    ],
                    resources=[pub_queue_arn],
                )
            )

        # Listener: receive and delete messages from the inbound queue.
        if sub_queue_arn:
            instance.role.add_to_principal_policy(
                iam.PolicyStatement(
                    effect=iam.Effect.ALLOW,
                    actions=[
                        "sqs:ReceiveMessage",
                        "sqs:DeleteMessage",
                        "sqs:ChangeMessageVisibility",
                        "sqs:GetQueueUrl",
                        "sqs:GetQueueAttributes",
                    ],
                    resources=[sub_queue_arn],
                )
            )

        # --- S3 superset archive bucket (opt-in; see README "S3 superset archive") ---
        # Created only when ARCHIVE_BUCKET_NAME is set at synth time, following
        # the same optional-env pattern as the SQS grants above -- an ordinary
        # `cdk deploy` without it neither creates the bucket nor changes any
        # IAM. RETAIN so no stack operation can ever take the archive with it.
        archive_bucket_name = os.environ.get("ARCHIVE_BUCKET_NAME")
        if archive_bucket_name:
            archive_bucket = s3.Bucket(
                self, "ArchiveBucket",
                bucket_name=archive_bucket_name,
                block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
                encryption=s3.BucketEncryption.S3_MANAGED,
                enforce_ssl=True,
                versioned=True,
                removal_policy=cdk.RemovalPolicy.RETAIN,
                lifecycle_rules=[
                    # Versioning is a safety net against overwrites, not a
                    # second archive: superseded versions expire.
                    s3.LifecycleRule(
                        noncurrent_version_expiration=cdk.Duration.days(90)
                    ),
                    # Abandoned multipart uploads otherwise linger forever as
                    # invisible billable storage.
                    s3.LifecycleRule(
                        abort_incomplete_multipart_upload_after=cdk.Duration.days(7)
                    ),
                ],
            )
            # Deliberately NO s3:DeleteObject: the bucket is a superset of all
            # archive content ever seen, and IAM enforces it -- even a buggy
            # sync job cannot delete an object. rclone needs list/get/put plus
            # the multipart actions for large-file uploads.
            instance.role.add_to_principal_policy(
                iam.PolicyStatement(
                    effect=iam.Effect.ALLOW,
                    actions=["s3:ListBucket", "s3:GetBucketLocation"],
                    resources=[archive_bucket.bucket_arn],
                )
            )
            instance.role.add_to_principal_policy(
                iam.PolicyStatement(
                    effect=iam.Effect.ALLOW,
                    actions=[
                        "s3:PutObject",
                        "s3:GetObject",
                        "s3:AbortMultipartUpload",
                        "s3:ListMultipartUploadParts",
                    ],
                    resources=[archive_bucket.arn_for_objects("*")],
                )
            )
            cdk.CfnOutput(self, "ArchiveBucketName", value=archive_bucket.bucket_name)

        # --- GitHub Actions OIDC deploy role (JIT SSH allowlisting) ---
        # The CI/CD deploy job assumes this role via OIDC (no long-lived keys) to
        # authorize/revoke the runner's SSH ingress on `sg`. Set the resulting
        # role ARN as the AWS_DEPLOY_ROLE_ARN secret in each GitHub Environment.
        github_repo = os.environ.get(
            "GITHUB_REPOSITORY", "newscorp-ghfb/nyp-video-librarian-backup-service"
        )

        # Only one IAM OIDC provider per URL is allowed per account, and most
        # accounts already have the GitHub one. Import it by default (its ARN is
        # deterministic from the account id). Set CREATE_GITHUB_OIDC_PROVIDER=true
        # to create it instead, for an account that does not have one yet.
        create_oidc_provider = os.environ.get(
            "CREATE_GITHUB_OIDC_PROVIDER", ""
        ).lower() in ("1", "true", "yes")
        if create_oidc_provider:
            oidc_provider = iam.OpenIdConnectProvider(
                self, "GitHubOidcProvider",
                url="https://token.actions.githubusercontent.com",
                client_ids=["sts.amazonaws.com"],
            )
        else:
            oidc_provider_arn = os.environ.get(
                "GITHUB_OIDC_PROVIDER_ARN",
                self.format_arn(
                    service="iam",
                    region="",  # IAM is global
                    resource="oidc-provider",
                    resource_name="token.actions.githubusercontent.com",
                ),
            )
            oidc_provider = iam.OpenIdConnectProvider.from_open_id_connect_provider_arn(
                self, "GitHubOidcProvider", oidc_provider_arn
            )

        deploy_role = iam.Role(
            self, "GitHubDeployRole",
            description="Assumed by GitHub Actions to manage JIT SSH ingress for backup-service",
            assumed_by=iam.OpenIdConnectPrincipal(
                oidc_provider,
                conditions={
                    "StringEquals": {
                        "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
                    },
                    # Restrict to this repository (any branch/environment).
                    "StringLike": {
                        "token.actions.githubusercontent.com:sub": f"repo:{github_repo}:*",
                    },
                },
            ),
        )

        # Upload deploy artifacts to the bucket (PutObject) and clean them up.
        deploy_bucket.grant_put(deploy_role)
        deploy_bucket.grant_delete(deploy_role)

        # Run the deploy via SSM: send a Run Command to this instance using the
        # AWS-managed shell document, and read back the result. SendCommand is
        # scoped to this instance and that document; the read-only status calls
        # do not support resource-level permissions and use "*".
        deploy_role.add_to_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,
                actions=["ssm:SendCommand"],
                resources=[
                    self.format_arn(
                        service="ec2",
                        resource="instance",
                        resource_name=instance.instance_id,
                    ),
                    self.format_arn(
                        service="ssm",
                        account="",  # AWS-managed documents have no account id
                        resource="document",
                        resource_name="AWS-RunShellScript",
                    ),
                ],
            )
        )
        deploy_role.add_to_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,
                actions=[
                    "ssm:GetCommandInvocation",
                    "ssm:ListCommandInvocations",
                ],
                resources=["*"],
            )
        )

        cdk.CfnOutput(self, "GitHubDeployRoleArn", value=deploy_role.role_arn)