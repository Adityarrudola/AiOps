import smtplib
from email.mime.text import MIMEText
from email.header import Header

class FakeSMTP(smtplib.SMTP):
    def __init__(self):
        pass
    def send_message(self, msg):
        # Python 3 smtplib send_message actually does:
        from email.generator import BytesGenerator
        from io import BytesIO
        b = BytesIO()
        g = BytesGenerator(b)
        g.flatten(msg, linesep='\r\n')
        return b.getvalue()

text_body = 'AIOps Alert!\n\nSeverity: CRITICAL\nMetric: CPU Usage Spike\nDescription: CPU deviated from EMA. Value:\xa097.7%\nRoot Cause: Container instability detected or CPU starvation'
msg = MIMEText(text_body, 'plain', 'utf-8')
msg['Subject'] = Header('[AIOps] CRITICAL Alert: CPU Usage Spike', 'utf-8')
msg['From'] = "adityarrudola@gmail.com"
msg['To'] = "adityarrudola@gmail.com"

try:
    FakeSMTP().send_message(msg)
    print("FakeSMTP send_message passed")
except Exception as e:
    print('Error in FakeSMTP:', repr(e))

