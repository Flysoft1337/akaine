"""7.3.1 server profile with disposable data and Flask's in-process client."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from flask import Flask

from core.bundle import BundleParser
from core.client_compat import character_row_for_app_version, song_download_prefix
from core.client_packs import pack_ids_for_dynamic_user
from core.config_manager import Config
from core.constant import Constant
from core.download import DownloadList, SonglistParser, UserDownload
from core.error import NoAccess, NoData
from core.song import Chart
from core.util import md5
from main import app as server_app, validate_runtime_config
from core.sql import Connect, MemoryDatabase
from tools.check_content import check_song_files
from server import auth, mission, others, score


class Client73Test(TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.root = Path(root)
        new_root = self.bundle('7.3.1', '7.3.1.1')
        self.enterContext(patch.multiple(
            Config, CLIENT_7_3_ENABLED=True,
            ALLOW_APPVERSION=['7.3.1'],
            BUNDLE_ASSETSET_PROFILES_ENABLED=False,
            BUNDLE_STRICT_MODE=True,
            BUNDLE_MANIFEST_7_3_SHA256=sha256(new_root).hexdigest(),
            FRESH_INSTALL_APP_BUNDLE_OVERRIDES={'7.3.1': '7.3.1.1'},
            FRESH_INSTALL_DEVICE_BUNDLE_OVERRIDES={},
            BUNDLE_DOWNLOAD_LINK_PREFIX_APP_OVERRIDES={'7.3.1': 'https://stage.invalid/v73'},
        ))
        self.enterContext(patch.object(Constant,'CONTENT_BUNDLE_FOLDER_PATH', root))
        self.enterContext(patch.object(Constant,'BUNDLE_DOWNLOAD_LINK_PREFIX','https://stage.invalid/legacy/'))
        for name in ('bundles','max_bundle_version','next_versions','version_tuple_bundles',
                     'profile_bundles','profile_edges','profile_targets','profile_anchors'):
            self.enterContext(patch.object(BundleParser,name,{}))
        BundleParser.get_bundles.cache_clear()
        self.addCleanup(BundleParser.get_bundles.cache_clear)
        BundleParser()
        app = Flask(__name__)
        app.register_blueprint(auth.bp)
        app.register_blueprint(others.bp)
        self.client = app.test_client()

    def bundle(self, app, version, previous=None, tags=True):
        fixture = {'applicationVersionNumber': app, 'versionNumber': version,
                   'previousVersionNumber': previous, 'uuid': 'fixture'}
        if app == '7.3.1' and tags:
            fixture['pathToDetails'] = {f'songs/{name}': b64encode(bytes([i])*32).decode()
                                        for i,name in enumerate(('songlist','packlist','unlocks'))}
        raw = json.dumps(fixture).encode()
        (self.root / f'{version}.json').write_bytes(raw)
        (self.root / f'{version}.cb').write_bytes(b'fixture')
        return raw

    def fetch(self, version='7.3.1', bundle=None):
        headers = {'AppVersion': version, 'DeviceId': 'old-device'}
        if bundle is not None:
            headers['ContentBundle'] = bundle
        return self.client.get('/game/content_bundle', headers=headers)

    def test_checked_song_files_are_served_by_tokenized_route(self):
        songs = self.root / 'songs'
        song = songs / 'fixture'
        song.mkdir(parents=True)
        local_file = song / 'base.ogg'
        metadata = {'fixture': {'files': ['base.ogg']}}
        with self.assertRaisesRegex(ValueError, 'fixture/base.ogg'):
            check_song_files(songs, metadata, is_remote=lambda _: False)
        local_file.write_bytes(b'test-only audio')
        self.assertEqual(check_song_files(songs, metadata, is_remote=lambda _: False), 1)
        MemoryDatabase()
        with Connect(in_memory=True) as cursor:
            download = UserDownload(cursor, SimpleNamespace(user_id=784501))
            download.song_id, download.file_name = 'fixture', 'base.ogg'
            download.generate_token()
            download.insert_download_token()
        with patch.object(Constant, 'SONG_FILE_FOLDER_PATH', str(songs)), \
                patch.object(Config, 'DOWNLOAD_USE_NGINX_X_ACCEL_REDIRECT', False):
            client = server_app.test_client()
            self.assertEqual(client.get('/download/fixture/base.ogg').status_code, 403)
            with client.get(f'/download/fixture/base.ogg?t={download.token}') as response:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data, local_file.read_bytes())

    def test_opt_in_required_even_with_permissive_legacy_configuration(self):
        for flag, allowed in ((False, []), (True, []), (False, ['7.3.1'])):
            with patch.multiple(Config, CLIENT_7_3_ENABLED=flag, ALLOW_APPVERSION=allowed), \
                    patch('server.auth.Connect') as connect:
                response = self.client.post('/auth/login', headers={'AppVersion': '7.3.1'})
                self.assertEqual(response.get_json()['error_code'], 5)
                connect.assert_not_called()

    def test_own_full_root_for_initial_and_legacy_bundle_no_downgrade(self):
        with patch('server.others.Connect'):
            for value in (None, '', '0.0.0', '0.0.1'):
                response = self.fetch(bundle=value)
                root, = response.get_json()['value']['orderedResults']
                self.assertEqual((root['appVersion'],root['contentBundleVersion']),('7.3.1','7.3.1.1'))
                self.assertEqual(root['bundleUrl'],'https://stage.invalid/v73/7.3.1.1.cb')
                self.assertEqual(response.headers['Cache-Control'],'private, no-store')
            for value in ('7.3.1.1', '7.3.1.2'):
                self.assertEqual(self.fetch(bundle=value).get_json()['value']['orderedResults'],[])
            self.assertEqual(self.fetch(bundle='invalid').status_code,400)

    def test_missing_profile_does_not_return_legacy_root(self):
        with patch.object(Config,'FRESH_INSTALL_APP_BUNDLE_OVERRIDES',{'7.3.1':'0.0.1'}), \
                patch('server.others.Connect'):
            self.assertEqual(self.fetch().status_code,503)
        self.bundle('7.3.1','7.3.1.1',previous='0.0.1')
        with self.assertRaisesRegex(ValueError,'full-root manifest'):
            BundleParser().re_init()

    def test_correctly_pinned_draft_still_cannot_be_served(self):
        draft = self.bundle('7.3.1','7.3.1.1',tags=False)
        with patch.object(Config,'BUNDLE_MANIFEST_7_3_SHA256',sha256(draft).hexdigest()):
            with self.assertRaisesRegex(ValueError,'lacks catalogue authentication tags'):
                BundleParser().re_init()

    def test_runtime_launch_requires_isolated_settings_and_reviewed_inputs(self):
        configuration = dict(
            USERNAME='fixture', PASSWORD='fixture', SECRET_KEY='fixture',
            HOST='127.0.0.1', ALLOW_APPVERSION=['7.3.1'],
            SET_LINKPLAY_SERVER_AS_SUB_PROCESS=False, LINKPLAY_HOST='',
            CHARACTER_FULL_UNLOCK=False, WORLD_SONG_FULL_UNLOCK=False,
            WORLD_SCENERY_FULL_UNLOCK=False, DYNAMIC_PACKS_FULL_CATALOG=False,
            INSECURE_LOCAL_OAUTH_COMPAT_ENABLED=False,
            ALLOW_SCORE_WITH_NO_SONG=False, DOWNLOAD_FORBID_WHEN_NO_ITEM=True,
            DYNAMIC_PACKS_ENABLED=True, DYNAMIC_PACKS_7_3_NATIVE_ACCEPTED=True,
            DOWNLOAD_LINK_PREFIX_7_3_1='https://stage.invalid/songs/',
            SONGLIST_7_3_SHA256='a'*64, SONG_METADATA_7_3_SHA256='b'*64,
        )
        with patch.multiple(Config,**configuration):
            validate_runtime_config()
            for field,value in (('HOST','0.0.0.0'),
                                ('DYNAMIC_PACKS_7_3_NATIVE_ACCEPTED',False),
                                ('DOWNLOAD_LINK_PREFIX_7_3_1','http://stage.invalid/songs/'),
                                ('BUNDLE_MANIFEST_7_3_SHA256','')):
                with self.subTest(field=field), patch.object(Config,field,value):
                    with self.assertRaises(RuntimeError):
                        validate_runtime_config()

    def test_local_bundle_tokens_cannot_use_legacy_cdn_prefix(self):
        with patch.object(Config,'BUNDLE_DOWNLOAD_LINK_PREFIX_APP_OVERRIDES',{}), \
                patch('server.others.Connect') as connection:
            self.client.application.add_url_rule('/bundle_download/<token>',endpoint='bundle_download',
                                                 view_func=lambda token: '')
            root,=self.fetch().get_json()['value']['orderedResults']
            self.assertIn('/bundle_download/',root['bundleUrl'])
            self.assertNotIn('stage.invalid',root['bundleUrl'])
            connection.return_value.__enter__.return_value.executemany.assert_called_once()

    def test_pack_capability_and_amiya_are_version_bound(self):
        row={'character':102,'is_char_uncapped':True}
        self.assertEqual(character_row_for_app_version(row,'0.0.1'),
                         {'character':0,'is_char_uncapped':False})
        self.assertEqual(character_row_for_app_version(row,'7.3.1'),row)
        with self.assertRaises(NoAccess):
            song_download_prefix('7.3.1','https://stage.invalid/legacy/')
        header={'AppVersion':'7.3.1','Akaine-Packs':'dynamic1'}
        with self.assertRaises(NoAccess):
            pack_ids_for_dynamic_user(None,header)
        packlist=self.root/'packlist'
        raw=b'{"packs":[{"id":"base"},{"id":"arknights"}]}'
        packlist.write_bytes(raw)
        with patch.multiple(Config,DYNAMIC_PACKS_ENABLED=True,DYNAMIC_PACKS_7_3_NATIVE_ACCEPTED=True,
                            DYNAMIC_CLIENT_7_3_PACKLIST_PATH=str(packlist),
                            DYNAMIC_CLIENT_7_3_PACKLIST_SHA256=sha256(raw).hexdigest(),
                            DYNAMIC_CLIENT_7_3_CATALOG_EPOCH='fixture'):
            class User:
                def _get_positive_pack_ids(self):
                    return []
            self.assertEqual(pack_ids_for_dynamic_user(User(),header,for_authorization=True),['base'])

    def test_download_catalogue_keeps_world_and_pack_entitlements_separate(self):
        songlist = self.root/'songs.json'
        metadata = self.root/'song_metadata.json'
        rows = [
            {'id':'hascome','set':'arknights','purchase':'arknights','remote_dl':True,
             'difficulties':[{'ratingClass':0}],
             'additional_files':[{'file_name':'video.mp4'},{'file_name':'fx.wav'}]},
            {'id':'renegadeark','set':'base','purchase':'','remote_dl':True,'world_unlock':True,
             'difficulties':[{'ratingClass':0}]},
        ]
        songlist.write_text(json.dumps({'songs':rows}),encoding='utf-8')
        hashes = {
            'hascome': {'files':['base.ogg','0.aff','video.mp4','fx.wav'],
                        'hashes':{'base.ogg':'a'*32,'0.aff':'b'*32,'video.mp4':'c'*32,'fx.wav':'f'*32}},
            'renegadeark': {'files':['base.ogg','0.aff'],
                            'hashes':{'base.ogg':'d'*32,'0.aff':'e'*32}},
        }
        metadata.write_text(json.dumps(hashes),encoding='utf-8')
        original_init = SonglistParser.__init__
        clear = (DownloadList.get_one_song_file_names.cache_clear,
                 DownloadList.get_all_song_ids.cache_clear)
        for clear_cache in clear:
            clear_cache()
            self.addCleanup(clear_cache)
        with patch.multiple(
                Config, SONGLIST_7_3_SHA256=sha256(songlist.read_bytes()).hexdigest(),
                SONG_METADATA_7_3_SHA256=sha256(metadata.read_bytes()).hexdigest(),
                SONG_FILE_HASH_PRE_CALCULATE=False, DOWNLOAD_FORBID_WHEN_NO_ITEM=True,
                DOWNLOAD_LINK_PREFIX_7_3_1='https://stage.invalid/songs/',
        ), patch.multiple(
                SonglistParser, has_songlist=False, songs={}, pack_info={},
                free_songs=set(), world_songs=set(), qa73_waves={},
        ), patch.object(SonglistParser,'__init__',lambda instance: original_init(instance,songlist)), \
                patch('core.download.SONG_METADATA_PATH',metadata), \
                patch('core.download.song_metadata',{}), patch('core.download.reload_dynamic_pack_catalog'):
            with self.assertRaises(NoAccess):
                DownloadList(app_version='7.3.1').add_songs(['hascome'])
            DownloadList.initialize_cache()
            self.assertFalse(SonglistParser.is_available_file('unknown','base.ogg'))
            self.assertTrue(SonglistParser.is_available_file('hascome','fx.wav'))
            self.assertFalse(SonglistParser.is_available_file('hascome','other.wav'))
            for packs,world,expected in (([],[],set()), (['arknights'],[],{'hascome'}),
                                         ([],['renegadeark'],{'renegadeark'})):
                user = SimpleNamespace(owned_pack_ids=packs, singles=[], world_songs=world)
                downloads = DownloadList(user=user,app_version='7.3.1')
                downloads.add_songs(['hascome','renegadeark'])
                self.assertEqual(set(downloads.urls),expected)
                if 'hascome' in expected:
                    self.assertEqual(downloads.urls['hascome']['additional_files'],[
                        {'checksum':'c'*32,'file_name':'video.mp4'},
                        {'checksum':'f'*32,'file_name':'fx.wav'},
                    ])
            metadata.write_text('{}',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'reviewed pin'):
                DownloadList.initialize_cache()
            with self.assertRaises(NoAccess):
                DownloadList(app_version='7.3.1').add_songs(['hascome'])

    def test_anomaly_song_downloads_expand_to_unlocked_targets_only(self):
        songlist = self.root / 'songs.json'
        metadata = self.root / 'song_metadata.json'
        rows = [
            {'id': 'axiumcrisis', 'set': 'vicious', 'purchase': 'vicious', 'remote_dl': True,
             'difficulties': [{'ratingClass': 0}]},
            {'id': 'grievouslady', 'set': 'vicious', 'purchase': 'vicious', 'remote_dl': True,
             'difficulties': [{'ratingClass': 0}]},
            {'id': 'etherstrike', 'set': 'luminous', 'purchase': 'luminous', 'remote_dl': True,
             'difficulties': [{'ratingClass': 0}]},
            {'id': 'fractureray', 'set': 'luminous', 'purchase': '', 'remote_dl': True,
             'world_unlock': True, 'difficulties': [{'ratingClass': 0}]},
        ]
        songlist.write_text(json.dumps({'songs': rows}), encoding='utf-8')
        hashes = {
            row['id']: {
                'files': ['base.ogg', '0.aff'],
                'hashes': {'base.ogg': f"{idx}" * 32, '0.aff': f"{idx + 4}" * 32},
            }
            for idx, row in enumerate(rows, 1)
        }
        metadata.write_text(json.dumps(hashes), encoding='utf-8')
        original_init = SonglistParser.__init__
        for clear_cache in (DownloadList.get_one_song_file_names.cache_clear,
                            DownloadList.get_all_song_ids.cache_clear):
            clear_cache()
            self.addCleanup(clear_cache)
        with patch.multiple(
                Config, SONGLIST_7_3_SHA256=sha256(songlist.read_bytes()).hexdigest(),
                SONG_METADATA_7_3_SHA256=sha256(metadata.read_bytes()).hexdigest(),
                SONG_FILE_HASH_PRE_CALCULATE=False, DOWNLOAD_FORBID_WHEN_NO_ITEM=True,
                DOWNLOAD_LINK_PREFIX_7_3_1='https://stage.invalid/songs/',
        ), patch.multiple(
                SonglistParser, has_songlist=False, songs={}, pack_info={},
                free_songs=set(), world_songs=set(), qa73_waves={},
        ), patch.object(SonglistParser, '__init__', lambda instance: original_init(instance, songlist)), \
                patch('core.download.SONG_METADATA_PATH', metadata), \
                patch('core.download.song_metadata', {}), patch('core.download.reload_dynamic_pack_catalog'):
            DownloadList.initialize_cache()
            for song_id, packs, world, expected in (
                ('axiumcrisis', ['vicious'], [], {'axiumcrisis', 'grievouslady'}),
                ('etherstrike', ['luminous'], ['fractureray'], {'etherstrike', 'fractureray'}),
                ('etherstrike', ['luminous'], [], {'etherstrike'}),
                ('axiumcrisis', [], [], set()),
            ):
                user = SimpleNamespace(owned_pack_ids=packs, singles=[], world_songs=world)
                downloads = DownloadList(user=user, app_version='7.3.1')
                downloads.add_songs([song_id])
                self.assertEqual(set(downloads.urls), expected)
            with patch.object(SonglistParser, 'get_user_unlocks', return_value={'axiumcrisis'}):
                user = SimpleNamespace(owned_pack_ids=['vicious'], singles=[], world_songs=[])
                downloads = DownloadList(user=user, app_version='7.3.1')
                downloads.add_songs(['axiumcrisis'])
                self.assertEqual(set(downloads.urls), {'axiumcrisis'})

    def test_april_fools_score_post_unranked_and_validation(self):
        db_path = self.root / 'af_score.db'
        with closing(sqlite3.connect(db_path)) as conn:
            conn.executescript('''
                create table user (
                    user_id integer primary key,
                    rating_ptt integer,
                    song_id text
                );
                create table user_kvdata (
                    user_id integer,
                    class text,
                    key text,
                    idx integer,
                    value text
                );
                create table best_score (
                    user_id integer,
                    song_id text,
                    difficulty integer
                );
                create table recent30 (
                    user_id integer,
                    song_id text,
                    difficulty integer
                );
                create table chart (
                    song_id text primary key,
                    rating_pst integer,
                    rating_prs integer,
                    rating_ftr integer,
                    rating_byn integer,
                    rating_etr integer
                );
                insert into user values (2000118, 1151, 'sayonarahatsukoi');
                insert into user values (2000119, 1200, 'sayonarahatsukoi');
            ''')

        app = Flask(__name__)
        app.register_blueprint(score.bp)
        client = app.test_client()
        headers = {'AppVersion': '7.3.1', 'Authorization': 'Bearer test-token'}

        def build_form(song_id, *, tamper=False):
            nonce = '1145141919810'
            song_hash = 'a' * 32
            difficulty = 2
            perfect = 100
            shiny = 50
            near = 0
            miss = 0
            score_val = 10000050
            health = 100
            modifier = 0
            clear_type = 3
            raw = (
                f'{nonce}{song_hash}{song_id}{difficulty}{score_val}'
                f'{shiny}{perfect}{near}{miss}{health}{modifier}{clear_type}'
            )
            sub_hash = '0' * 32 if tamper else md5(raw + md5(f'2000118{song_hash}'))
            return {
                'song_token': nonce,
                'song_hash': song_hash,
                'song_id': song_id,
                'difficulty': str(difficulty),
                'score': str(score_val),
                'shiny_perfect_count': str(shiny),
                'perfect_count': str(perfect),
                'near_count': str(near),
                'miss_count': str(miss),
                'health': str(health),
                'modifier': str(modifier),
                'clear_type': str(clear_type),
                'beyond_gauge': '0',
                'submission_hash': sub_hash,
            }

        with patch('server.score.Connect', lambda: Connect(str(db_path))), \
                patch('server.auth.Connect', lambda: Connect(str(db_path))), \
                patch('server.auth.UserAuth.token_get_id', lambda _self: 2000118), \
                patch('core.download.get_song_file_md5', lambda *_a, **_kw: None), \
                patch.object(Config, 'HIDE_GLOBAL_RANK_USER_IDS', []):
            for af_song_id in ('unknownrmx', 'lfdyrmx'):
                resp = client.post('/score/song', data=build_form(af_song_id), headers=headers)
                self.assertEqual(resp.status_code, 200)
                body = resp.get_json()
                self.assertTrue(body['success'])
                self.assertEqual(body['value'], {
                    'user_rating': 11510,
                    'finale_challenge_higher': False,
                    'global_rank': 2,
                    'finale_play_value': 0.0,
                })

            bad_resp = client.post('/score/song', data=build_form('unknownrmx', tamper=True), headers=headers)
            bad_body = bad_resp.get_json()
            self.assertFalse(bad_body['success'])
            self.assertEqual(bad_body['error_code'], 107)

        with closing(sqlite3.connect(db_path)) as conn:
            self.assertEqual(conn.execute('select count(*) from best_score').fetchone()[0], 0)
            self.assertEqual(conn.execute('select count(*) from recent30').fetchone()[0], 0)
            self.assertEqual(
                conn.execute('select song_id from user where user_id = 2000118').fetchone()[0],
                'sayonarahatsukoi',
            )

    def test_missing_chart_raises_error_108_not_120(self):
        db_path = self.root / 'chart_missing.db'
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute('''
                create table chart (
                    song_id text primary key,
                    rating_pst integer,
                    rating_prs integer,
                    rating_ftr integer,
                    rating_byn integer,
                    rating_etr integer
                )
            ''')
        with patch.object(Config, 'ALLOW_SCORE_WITH_NO_SONG', False), Connect(str(db_path)) as c:
            with self.assertRaises(NoData) as ctx:
                Chart(c, 'nonexistent_song_xyz', 2).select()
            self.assertEqual(ctx.exception.error_code, 108)

    def test_mission_claim_passes_app_version_to_user_to_dict(self):
        db_path = self.root / 'mission_claim.db'
        sqlite3.connect(db_path).close()

        class _StubMission:
            def __init__(self, _c):
                pass
            def user_claim_mission(self, _user):
                pass
            def to_dict(self, has_items=False):
                return {'mission_id': 'stub_m', 'has_items': has_items}

        captured = {}

        def _fake_to_dict(self, client_pack_projection=None, app_version=None):
            captured['app_version'] = app_version
            return {'user_id': self.user_id, 'packs': []}

        app = Flask(__name__)
        app.register_blueprint(mission.bp)
        client = app.test_client()
        with patch('server.mission.Connect', lambda: Connect(str(db_path))), \
                patch('server.auth.Connect', lambda: Connect(str(db_path))), \
                patch('server.auth.UserAuth.token_get_id', lambda _self: 2000118), \
                patch.dict(mission.MISSION_DICT, {'stub_m': _StubMission}), \
                patch('server.mission.UserOnline.to_dict', _fake_to_dict):
            resp = client.post(
                '/mission/me/claim',
                data={'mission_1': 'stub_m'},
                headers={'AppVersion': '7.3.1', 'Authorization': 'Bearer test-token'},
            )
            self.assertEqual(resp.status_code, 200)
            body = resp.get_json()
            self.assertTrue(body['success'])
            self.assertEqual(captured.get('app_version'), '7.3.1')

    def test_download_catalogue_indexes_731_empty_purchase_songs(self):
        songlist = self.root / 'songs.json'
        metadata = self.root / 'song_metadata.json'
        rows = [
            {'id': 'packsong', 'set': 'arknights', 'purchase': '', 'remote_dl': True,
             'difficulties': [{'ratingClass': 0}]},
            {'id': 'singlesong', 'set': 'single', 'purchase': '', 'remote_dl': True,
             'difficulties': [{'ratingClass': 0}]},
            {'id': 'fractureray', 'set': 'luminous', 'purchase': '', 'remote_dl': True,
             'world_unlock': True, 'difficulties': [{'ratingClass': 0}]},
        ]
        songlist.write_text(json.dumps({'songs': rows}), encoding='utf-8')
        hashes = {
            row['id']: {'files': ['base.ogg', '0.aff'],
                        'hashes': {'base.ogg': 'a' * 32, '0.aff': 'b' * 32}}
            for row in rows
        }
        metadata.write_text(json.dumps(hashes), encoding='utf-8')
        original_init = SonglistParser.__init__
        for clear_cache in (DownloadList.get_one_song_file_names.cache_clear,
                            DownloadList.get_all_song_ids.cache_clear):
            clear_cache()
            self.addCleanup(clear_cache)

        with patch.multiple(
                Config, SONGLIST_7_3_SHA256=sha256(songlist.read_bytes()).hexdigest(),
                SONG_METADATA_7_3_SHA256=sha256(metadata.read_bytes()).hexdigest(),
                SONG_FILE_HASH_PRE_CALCULATE=False, DOWNLOAD_FORBID_WHEN_NO_ITEM=True,
                DOWNLOAD_LINK_PREFIX_7_3_1='https://stage.invalid/songs/',
        ), patch.multiple(
                SonglistParser, has_songlist=False, songs={}, pack_info={},
                free_songs=set(), world_songs=set(), qa73_waves={},
        ), patch.object(SonglistParser, '__init__', lambda instance: original_init(instance, songlist)), \
                patch('core.download.SONG_METADATA_PATH', metadata), \
                patch('core.download.song_metadata', {}), patch('core.download.reload_dynamic_pack_catalog'):
            DownloadList.initialize_cache()
            for packs, singles, world, expected in (
                ([], [], [], set()),
                (['arknights'], [], [], {'packsong'}),
                ([], ['singlesong'], [], {'singlesong'}),
                (['luminous'], [], [], set()),
                ([], [], ['fractureray'], {'fractureray'}),
            ):
                user = SimpleNamespace(owned_pack_ids=packs, singles=singles, world_songs=world)
                downloads = DownloadList(user=user, app_version='7.3.1')
                downloads.add_songs(['packsong', 'singlesong', 'fractureray'])
                self.assertEqual(set(downloads.urls), expected)

        with patch.object(Config, 'CLIENT_7_3_ENABLED', False), \
                patch.multiple(SonglistParser, pack_info={}, free_songs=set(), world_songs=set()):
            parser = SonglistParser.__new__(SonglistParser)
            parser.parse_one_unlock({'id': 'legacy_empty', 'set': 'arknights', 'purchase': ''})
            self.assertEqual(SonglistParser.pack_info, {})
