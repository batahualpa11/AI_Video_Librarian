import boto3
import os

class SQSMessagePublisher:
    def __init__(self, queue_url=None, region_name=None):
        self.sqs = boto3.client(
            'sqs',
            region_name=region_name if region_name else os.environ.get('AWS_REGION'),
            aws_access_key_id=os.environ.get('AWS_ACCESS_KEY_ID'),
            aws_secret_access_key=os.environ.get('AWS_SECRET_ACCESS_KEY'),
            # aws_session_token=os.environ.get('AWS_SESSION_TOKEN'),
        )
        self.queue_url = queue_url if queue_url else os.environ.get('SQS_PUB_QUEUE_URL')
        if not self.queue_url:
            raise ValueError("SQS_PUB_QUEUE_URL environment variable or queue_url parameter must be set.")

    def publish_message(self, message_body, message_attributes=None):
        """
        Publishes a message to the SQS queue.

        :param message_body: The content of the message.
        :param message_attributes: (Optional) A dictionary of message attributes.
        :return: The response from the SQS send_message call.
        """
        try:
            response = self.sqs.send_message(
                QueueUrl=self.queue_url,
                MessageBody=message_body,
                MessageAttributes=message_attributes if message_attributes else {}
            )
            print(f"Message published successfully: {response.get('MessageId')}")
            return response
        except Exception as e:
            print(f"Error publishing message: {e}")
            raise

if __name__ == '__main__':
    # Example usage:
    # Set environment variable SQS_PUB_QUEUE_URL before running, or pass it to the constructor
    # export SQS_PUB_QUEUE_URL="YOUR_SQS_QUEUE_URL"
    try:
        publisher = SQSMessagePublisher()
        publisher.publish_message("Hello from SQS Publisher!",
                                  message_attributes={
                                      'MessageType': {
                                          'DataType': 'String',
                                          'StringValue': 'TestMessage'
                                      }
                                  })
    except ValueError as e:
        print(f"Configuration error: {e}")
    except Exception as e:
        print(f"An unexpected error occurred: {e}")
