import smtplib
from email.mime.text import MIMEText
from email.header import Header

# Let's test the description string with a non-breaking space
description = "CPU deviated from EMA. Value:\xa097.7%"

try:
    text_body = f"AIOps Alert!\n\nSeverity: CRITICAL\nMetric: CPU Usage Spike\nDescription: {description}\nRoot Cause: Container instability detected or CPU starvation"
    msg = MIMEText(text_body, 'plain', 'utf-8')
    print("msg built")
except Exception as e:
    print('Error in msg built:', repr(e))

try:
    msg['Subject'] = Header("[AIOps] CRITICAL Alert: CPU Usage Spike", 'utf-8')
    msg['From'] = "adityarrudola@gmail.com"
    msg['To'] = "adityarrudola@gmail.com"
    print("msg headers set")
except Exception as e:
    print('Error in msg headers:', repr(e))

try:
    # Let's try converting to string, which send_message does internally
    s = msg.as_string()
    print("msg as string works")
except Exception as e:
    print('Error in as_string:', repr(e))

