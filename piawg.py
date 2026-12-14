import requests
import json
from requests_toolbelt.adapters import host_header_ssl
import urllib3
import subprocess
import urllib.parse

# PIA uses the CN attribute for certificates they issue themselves.
# This will be deprecated by urllib3 at some point in the future, and generates a warning (that we ignore).
urllib3.disable_warnings(urllib3.exceptions.SubjectAltNameWarning)


class piawg:
    def __init__(self):
        self.server_list = {}
        self.get_server_list()
        self.region = None
        self.token = None
        self.last_error = None
        self.publickey = None
        self.privatekey = None
        self.connection = None

    def get_server_list(self):
        # Use newest version of PIA serverlist ("v6" as of 20221202)
        r = requests.get('https://serverlist.piaservers.net/vpninfo/servers/v6')
        # Only process first line of response, there's some base64 data at the end we're ignoring
        data = json.loads(r.text.splitlines()[0])
        for server in data['regions']:
            self.server_list[server['name']] = server

    def set_region(self, region_name):
        self.region = region_name

    def get_token(self, username, password):
        self.last_error = None

        try:
            token_response = requests.post(
                'https://www.privateinternetaccess.com/api/client/v2/token',
                data={'username': username, 'password': password},
                timeout=15,
            )
        except requests.RequestException as exc:
            self.last_error = 'Unable to reach PIA token API: {}'.format(exc)
        else:
            if token_response.status_code == 200:
                try:
                    token_data = token_response.json()
                except ValueError:
                    token_data = {}

                token = token_data.get('token')
                if token:
                    self.token = token
                    return True

                if token_response.text.strip():
                    self.last_error = 'PIA token API returned an unexpected response format.'
            elif token_response.status_code == 401:
                self.last_error = 'PIA rejected credentials. Use the PIA manual-connection username/password.'
            else:
                self.last_error = 'PIA token API request failed with status {}.'.format(token_response.status_code)

        meta_servers = self.server_list[self.region]['servers']['meta']

        # Some tricks to verify PIA certificate, even though we're sending requests to an IP and not a proper domain
        # https://toolbelt.readthedocs.io/en/latest/adapters.html#requests_toolbelt.adapters.host_header_ssl.HostHeaderSSLAdapter
        s = requests.Session()
        s.mount('https://', host_header_ssl.HostHeaderSSLAdapter())
        s.verify = 'ca.rsa.4096.crt'

        for server in meta_servers:
            meta_cn = server['cn']
            meta_ip = server['ip']

            try:
                r = s.get("https://{}/authv3/generateToken".format(meta_ip), headers={"Host": meta_cn},
                          auth=(username, password), timeout=10)
            except requests.RequestException:
                continue

            try:
                data = r.json()
            except ValueError:
                continue

            if r.status_code == 200 and data.get('status') == 'OK':
                self.token = data['token']
                return True

        if self.last_error is None:
            self.last_error = 'All region metadata token endpoints failed or timed out.'

        return False

    def generate_keys(self):
        self.privatekey = subprocess.run(['wg', 'genkey'], stdout=subprocess.PIPE, encoding="utf-8").stdout.strip()
        self.publickey = subprocess.run(['wg', 'pubkey'], input=self.privatekey, stdout=subprocess.PIPE,
                                        encoding="utf-8").stdout.strip()

    def addkey(self):
        wg_servers = self.server_list[self.region]['servers']['wg']

        s = requests.Session()
        s.mount('https://', host_header_ssl.HostHeaderSSLAdapter())
        s.verify = 'ca.rsa.4096.crt'

        last_response = b''
        for server in wg_servers:
            cn = server['cn']
            ip = server['ip']

            try:
                r = s.get("https://{}:1337/addKey?pt={}&pubkey={}".format(ip, urllib.parse.quote(self.token),
                                                                          urllib.parse.quote(self.publickey)), headers={"Host": cn}, timeout=10)
            except requests.RequestException:
                continue

            last_response = r.content
            try:
                data = r.json()
            except ValueError:
                continue

            if r.status_code == 200 and data.get('status') == 'OK':
                self.connection = data
                return True, r.content

        return False, last_response
