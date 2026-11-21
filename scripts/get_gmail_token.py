"""Run locally on the computer with your browser. Never commit the output."""
import os
from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ['https://www.googleapis.com/auth/gmail.readonly', 'https://www.googleapis.com/auth/gmail.send']

def main():
    flow = InstalledAppFlow.from_client_config({'installed': {
        'client_id': os.environ['GMAIL_CLIENT_ID'], 'client_secret': os.environ['GMAIL_CLIENT_SECRET'],
        'auth_uri': 'https://accounts.google.com/o/oauth2/auth', 'token_uri': 'https://oauth2.googleapis.com/token',
        'redirect_uris': ['http://localhost']}}, SCOPES)
    credentials = flow.run_local_server(port=0, access_type='offline', prompt='consent')
    print('Refresh token (store privately as GMAIL_REFRESH_TOKEN):')
    print(credentials.refresh_token)

if __name__ == '__main__':
    main()
