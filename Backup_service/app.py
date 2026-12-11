import aws_cdk as cdk
from backup_service_stack import BackupServiceStack

app = cdk.App()
BackupServiceStack(
    app,
    "NypVideoLibrarianBackupServiceStack",
    env=cdk.Environment(account="310119923593", region="us-east-1"),
)
app.synth()
