import boto3
import os
import time

class SQSMessageListener:
    def __init__(self, queue_url=None, region_name=None):
        self.sqs = boto3.client(
            'sqs',
            region_name=region_name if region_name else os.environ.get('AWS_REGION'),
            aws_access_key_id=os.environ.get('AWS_ACCESS_KEY_ID'),
            aws_secret_access_key=os.environ.get('AWS_SECRET_ACCESS_KEY'),
            # aws_session_token=os.environ.get('AWS_SESSION_TOKEN'),
        )
        self.queue_url = queue_url if queue_url else os.environ.get('SQS_SUB_QUEUE_URL')
        if not self.queue_url:
            raise ValueError("SQS_SUB_QUEUE_URL environment variable or queue_url parameter must be set.")

    def listen_for_messages(self, wait_time_seconds=20, max_number_of_messages=1):
        """
        Listens for messages on the SQS queue.

        :param wait_time_seconds: The duration (in seconds) for which the call waits for a message to arrive in the queue before returning.
        :param max_number_of_messages: The maximum number of messages to return.
        :return: A list of messages.
        """
        print(f"Listening for messages on {self.queue_url}...")
        try:
            response = self.sqs.receive_message(
                QueueUrl=self.queue_url,
                MaxNumberOfMessages=max_number_of_messages,
                WaitTimeSeconds=wait_time_seconds,
                MessageAttributeNames=['All']
            )
            messages = response.get('Messages', [])
            if messages:
                print(f"Received {len(messages)} message(s).")
            return messages
        except Exception as e:
            print(f"Error receiving messages: {e}")
            raise

    def process_message(self, message):
        """
        Processes a single SQS message. This method should be overridden by subclasses
        or a custom handler should be passed.

        :param message: The SQS message to process.
        """
        print(f"Processing message: {message.get('Body')}")
        # Implement your message processing logic here
        pass

    def delete_message(self, receipt_handle):
        """
        Deletes a message from the SQS queue.

        :param receipt_handle: The receipt handle of the message to delete.
        """
        try:
            self.sqs.delete_message(
                QueueUrl=self.queue_url,
                ReceiptHandle=receipt_handle
            )
            print(f"Message with receipt handle {receipt_handle} deleted.")
        except Exception as e:
            print(f"Error deleting message: {e}")
            raise

    def start_listening(self, poll_interval_seconds=5, wait_time_seconds=20, max_number_of_messages=1):
        """
        Starts a continuous listening loop for SQS messages.

        :param poll_interval_seconds: Time to wait between polling attempts if no messages are received.
        :param wait_time_seconds: The duration (in seconds) for which the call waits for a message to arrive in the queue before returning.
        :param max_number_of_messages: The maximum number of messages to return.
        """
        while True:
            try:
                messages = self.listen_for_messages(wait_time_seconds, max_number_of_messages)
                if messages:
                    for message in messages:
                        self.process_message(message)
                        self.delete_message(message['ReceiptHandle'])
                else:
                    print(f"No messages received. Polling again in {poll_interval_seconds} seconds...")
                    time.sleep(poll_interval_seconds)
            except KeyboardInterrupt:
                print("Stopping listener.")
                break
            except Exception as e:
                print(f"An error occurred during listening: {e}")
                print(f"Retrying in {poll_interval_seconds} seconds...")
                time.sleep(poll_interval_seconds)

if __name__ == '__main__':
    # Example usage:
    # Set environment variable SQS_SUB_QUEUE_URL and AWS_REGION before running, or pass them to the constructor
    # export SQS_SUB_QUEUE_URL="YOUR_SQS_QUEUE_URL"
    # export AWS_REGION="YOUR_AWS_REGION"
    try:
        listener = SQSMessageListener()
        # To start a continuous listener:
        # listener.start_listening()

        # Or to listen for a single batch of messages:
        messages = listener.listen_for_messages()
        for msg in messages:
            listener.process_message(msg)
            listener.delete_message(msg['ReceiptHandle'])

    except ValueError as e:
        print(f"Configuration error: {e}")
    except Exception as e:
        print(f"An unexpected error occurred: {e}")
