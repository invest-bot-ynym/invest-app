// Service Worker。配るファイル一式をオフライン用に Cache Storage へ保存し、同じオリジンの GET に返す。
// 計画: docs/plans/2026-12-08-browser-runtime-p1.md Task 6。
// 印（`7b4b63d9f67775e2`・`1797718245`・`{"b/7b4b63d9f67775e2/app.zip":"d959624ff7b70567373d241ead9c5afe2b63f134f8aad9ab891b8a025a16c75c","b/7b4b63d9f67775e2/data/check-market.db":"cf06170e52f4750909e29142c31fb1002e784e1c89ea8c7bf1c223d27d7ff418","b/7b4b63d9f67775e2/data/check-personal.db":"980f2ec7966e6d8ccb8ea6b3aef50547c514c642c77ceface7fbbf85b3325c9c","b/7b4b63d9f67775e2/pyodide/annotated_doc-0.0.4-py3-none-any.whl":"bd8a65589ba73f155b4a9a837deadf93a4d63c109c9153abdd607cd4efce856c","b/7b4b63d9f67775e2/pyodide/annotated_types-0.8.0-py3-none-any.whl":"7b7a2709e6e43ad07772e45e97ac8ae60d7e31d35b6b04837921428787c8e06e","b/7b4b63d9f67775e2/pyodide/anyio-4.14.2-py3-none-any.whl":"7694a0efed529524c4768edfed1fb4b0e1118b59205a3e92848689bed0e21ac7","b/7b4b63d9f67775e2/pyodide/cffi-2.0.0-cp314-cp314-pyemscripten_2026_0_wasm32.whl":"755b9b3fecb0fa0d2e431fb9fbd9cd6b43d4b72651fbe716dfada3d04af30144","b/7b4b63d9f67775e2/pyodide/cryptography-47.0.0-cp314-abi3-pyemscripten_2026_0_wasm32.whl":"6d34fae95439e96d4c9c1659e39b81cf2765059a2990a9e7d27685ab56413202","b/7b4b63d9f67775e2/pyodide/fastapi-0.140.7-py3-none-any.whl":"ee05acf939e212bef7fe5eb7307ca71baba3846ea485da3782f9561db1bf8916","b/7b4b63d9f67775e2/pyodide/idna-3.18-py3-none-any.whl":"c67f3b8c857eedf8fd511cf5a9ac98d77042fdb359d187f76963ab56d7191832","b/7b4b63d9f67775e2/pyodide/jinja2-3.1.6-py3-none-any.whl":"16cb7b1846bf6ad8636e717b0d2895ffdb2a1778d0eafc0b06bbcf4370aacc3d","b/7b4b63d9f67775e2/pyodide/markupsafe-3.0.3-cp314-cp314-pyemscripten_2026_0_wasm32.whl":"e6421676af249f8d324dba89c92036aec3ddbc9c9aa9d49a591e05687b12fee7","b/7b4b63d9f67775e2/pyodide/pycparser-3.12-py3-none-any.whl":"a6691b88ccc8a13a398ab9ecd556aaef73bb85d03377d030eceb4a151962a67b","b/7b4b63d9f67775e2/pyodide/pydantic-2.12.5-py3-none-any.whl":"ca11fb37ed0ec55cc7d77cba6a449044aededc3ee7d6fc285ad6cdeb896106b8","b/7b4b63d9f67775e2/pyodide/pydantic_core-2.41.5-cp314-cp314-pyemscripten_2026_0_wasm32.whl":"01f8c137cab55d648094614dd78792b42935baf9e9bccdda8940025b67436f75","b/7b4b63d9f67775e2/pyodide/pyodide-lock.json":"8c4f6efff81ac9c9a93b823042edec7a24e9af8885683c81c436a5a556c286c8","b/7b4b63d9f67775e2/pyodide/pyodide.asm.mjs":"195bb9922868313d05d256c5060f4eb8bbe2f24794d7710b7744b92cf76c038c","b/7b4b63d9f67775e2/pyodide/pyodide.asm.wasm":"e14d49ceca9b4a0e274ea918f3a898de2d3880b6e5573a6cfe1a2267ecc70329","b/7b4b63d9f67775e2/pyodide/pyodide.mjs":"1bb8cc14f9405aaa7cd4e00c12edd0a8539de9cc026618d6ee5a9663f367dc70","b/7b4b63d9f67775e2/pyodide/python_multipart-0.0.32-py3-none-any.whl":"5fa4e7bf3baef42dc7b7acd1cf44ff8612fa0bfe698164846119d29493bb04f9","b/7b4b63d9f67775e2/pyodide/python_stdlib.zip":"2bd3394a145bfbbe5bbc9d9d6ab9136abbb986c6fef6c142b3a2962227aa5c28","b/7b4b63d9f67775e2/pyodide/sqlalchemy-2.0.59-py3-none-any.whl":"9130bbff038864e1f6ac14bb0c876344316e481d46984f8be283f4ec150944f0","b/7b4b63d9f67775e2/pyodide/starlette-1.3.1-py3-none-any.whl":"f331c19413c5a73c311fa7797ef9dcf8b8e22ba2286819e5b3eb4e066c5d9184","b/7b4b63d9f67775e2/pyodide/typing_extensions-4.16.0-py3-none-any.whl":"c25dd870d7afda4a1958f76264cc4e708553dc8a0936715ba841af8a622d640f","b/7b4b63d9f67775e2/pyodide/typing_inspection-0.4.2-py3-none-any.whl":"2152402de601f44b5574efca7609b71891d2b3527f579676e794853e7bfb4c56","b/7b4b63d9f67775e2/pyodide/tzdata-2026.3-py2.py3-none-any.whl":"410b3baebd363f999b4abc87af545d12490e35a57098b847f9be446b31ce0232","b/7b4b63d9f67775e2/schema_heads.json":"c310fc7a3d32e5d19253ba2c3b2ef8e3e668813fbc51455bf74d2852e20c4396","b/7b4b63d9f67775e2/shell.css":"3f3beb59a3af6fc5a3bf5f91b7b04a2df74541083fd993af8845d00bbde9abc0","b/7b4b63d9f67775e2/shell.js":"490e9acb357d6e5482277b1c984e1d88ea307b92e170191ac04cd07814d9b415","b/7b4b63d9f67775e2/snapshot.json":"9dd2830eeb5a917866fe939199ee01269ac29d53fea46ba5638d0c7135dd7aa2","b/7b4b63d9f67775e2/so/00.so":"4f531f20ac67dbb01a6770a77ccd1a5899cd3d7e4943991e2aa5c148a2f4cb58","b/7b4b63d9f67775e2/so/01.so":"641c1f20c75c5632559bf465f82cb83b83d15fd87920f12113d5499ffde612b4","b/7b4b63d9f67775e2/so/02.so":"547073fefee009e3e8daa0e28d4cd108752cab59392b6a556b3095d5bee3982f","b/7b4b63d9f67775e2/so/03.so":"94477475eb48c67b6b25fd47a7955c1d01479f7971522aff90215bb517be8246","b/7b4b63d9f67775e2/so/so.json":"6664377ef58f15ccd767566a975e54f07bd6f1984b82f8f664dfd35916f5b34d","b/7b4b63d9f67775e2/static/css/chart.css":"a342d907835b954610d778570c96de9491e88f22f41b119ecccbdca1c62682e9","b/7b4b63d9f67775e2/static/css/history.css":"2c72f6e2719a9a906675982b4f74c2037b3f7d15cbabcd2ef9931b4258d4b3db","b/7b4b63d9f67775e2/static/css/holdings.css":"506a13d973edf16159584f488a79748f749fcc5821938e1f6af898cce1a7c826","b/7b4b63d9f67775e2/static/css/home.css":"3413fbf8a2ae225bd8bebc9f48206f110c13c249d37fd27abb24adfe15e1c84c","b/7b4b63d9f67775e2/static/css/layout.css":"8beaccf9cf3f2160d2c8737bbdae0e3a3394a04d8e305982a4160ab16b8e2802","b/7b4b63d9f67775e2/static/css/prompt.css":"1d744744853ec496a3cb88499710141d2dd8d2d62606bb44ca17fc479bb46eb1","b/7b4b63d9f67775e2/static/css/screening.css":"baf0e5350245f834097bb129b936e53db677560a2c5b90d2554246b71e33cc32","b/7b4b63d9f67775e2/static/css/settings.css":"2a8276d1a0f7ce36d214ae2356bf009afee6116af36bc21485efb2773f767d68","b/7b4b63d9f67775e2/static/css/tokens-utilities.css":"d78a4506dc97cf563d05bf241ff2b5b1c18218d2e0e8aa38e6809f01e0235d49","b/7b4b63d9f67775e2/static/css/tokens.css":"a8665f7dfcbf854dddae029ce1f42b14460c42f0c9e1f6c95e9185d4db14aad7","b/7b4b63d9f67775e2/static/css/unlock.css":"9f2f3e61b5f8e492fbd73f562d0d864e2d4f9a30e6c17dbbc2ce557a4f00e935","b/7b4b63d9f67775e2/static/favicon.svg":"58bb00dc74268fd7dbe9b38fe148bb784c2b40f082f4829ed57bf2250f28f658","b/7b4b63d9f67775e2/static/fonts/JetBrainsMono-Bold.woff2":"c503cc5ec5f8b2c7666b7ecda1adf44bd45f2e6579b2eba0fc292150416588a2","b/7b4b63d9f67775e2/static/fonts/JetBrainsMono-Regular.woff2":"a9cb1cd82332b23a47e3a1239d25d13c86d16c4220695e34b243effa999f45f2","b/7b4b63d9f67775e2/static/fonts/OFL-ZenOldMincho.txt":"469d214f9842809659c827b7f2adaf40ec0df6efdd5fe18b7127665c32aafaec","b/7b4b63d9f67775e2/static/fonts/OFL.txt":"30f0c136e3c88e422d0791acd97238870f9054a9729bc34cf2ff0d4ed8cac4ad","b/7b4b63d9f67775e2/static/fonts/ZenOldMincho-Black-subset.woff2":"e8f08bad953a2779d8072dbd0bd631f2e73c1b41b2deca14e711a05d8a57c650","b/7b4b63d9f67775e2/static/js/copy_prompt.js":"7f8ecc2f4ddcdba15343dc2a28ce06082851dcc51ca7ec39d8ffbe52c3176c60","b/7b4b63d9f67775e2/worker.js":"73dc108ce0a13c15d7da6be409c852d3f8a5683b4c248eb2033b2a48edd95e93","index.html":"3e0d69400ee8c690384ee6a03880fcb805cf8e099cc52f4247164f7d2a91520f"}`）はビルドが埋める（tools/build_web/bundle.py）。
// FILES は `sw.js` 以外の全ファイルの {置き場の根からの相対パス: sha256}。
//
// - install: FILES の全部（wasm を含む）を `cache: "reload"` で取り、sha256 を照らす。1 つでも違えば install を失敗させ、
//   キャッシュを残さない（版の違うファイルが黙って混ざらないようにする）。成功したら `skipWaiting()`
// - `clients.claim()` は呼ばない（P0 で原因を特定できていない動きがあったため）。初回のページは制御の外で動く
// - activate: `app-` で始まるほかの版のキャッシュを消す
// - fetch: 同じオリジンの GET で FILES にあるパスだけキャッシュから返す。無ければネットワークへ
// - message `{type: "status"}`: 自分の版のキャッシュに FILES が全部そろっているかを返す
// ⚠ 秘密は扱わない。データから組み立てたコードを動かさない（取るのは FILES のファイルだけ）。
"use strict";

const BUILD_ID = "7b4b63d9f67775e2";
const BUILD_SEQ = 1797718245;
const FILES = {"b/7b4b63d9f67775e2/app.zip":"d959624ff7b70567373d241ead9c5afe2b63f134f8aad9ab891b8a025a16c75c","b/7b4b63d9f67775e2/data/check-market.db":"cf06170e52f4750909e29142c31fb1002e784e1c89ea8c7bf1c223d27d7ff418","b/7b4b63d9f67775e2/data/check-personal.db":"980f2ec7966e6d8ccb8ea6b3aef50547c514c642c77ceface7fbbf85b3325c9c","b/7b4b63d9f67775e2/pyodide/annotated_doc-0.0.4-py3-none-any.whl":"bd8a65589ba73f155b4a9a837deadf93a4d63c109c9153abdd607cd4efce856c","b/7b4b63d9f67775e2/pyodide/annotated_types-0.8.0-py3-none-any.whl":"7b7a2709e6e43ad07772e45e97ac8ae60d7e31d35b6b04837921428787c8e06e","b/7b4b63d9f67775e2/pyodide/anyio-4.14.2-py3-none-any.whl":"7694a0efed529524c4768edfed1fb4b0e1118b59205a3e92848689bed0e21ac7","b/7b4b63d9f67775e2/pyodide/cffi-2.0.0-cp314-cp314-pyemscripten_2026_0_wasm32.whl":"755b9b3fecb0fa0d2e431fb9fbd9cd6b43d4b72651fbe716dfada3d04af30144","b/7b4b63d9f67775e2/pyodide/cryptography-47.0.0-cp314-abi3-pyemscripten_2026_0_wasm32.whl":"6d34fae95439e96d4c9c1659e39b81cf2765059a2990a9e7d27685ab56413202","b/7b4b63d9f67775e2/pyodide/fastapi-0.140.7-py3-none-any.whl":"ee05acf939e212bef7fe5eb7307ca71baba3846ea485da3782f9561db1bf8916","b/7b4b63d9f67775e2/pyodide/idna-3.18-py3-none-any.whl":"c67f3b8c857eedf8fd511cf5a9ac98d77042fdb359d187f76963ab56d7191832","b/7b4b63d9f67775e2/pyodide/jinja2-3.1.6-py3-none-any.whl":"16cb7b1846bf6ad8636e717b0d2895ffdb2a1778d0eafc0b06bbcf4370aacc3d","b/7b4b63d9f67775e2/pyodide/markupsafe-3.0.3-cp314-cp314-pyemscripten_2026_0_wasm32.whl":"e6421676af249f8d324dba89c92036aec3ddbc9c9aa9d49a591e05687b12fee7","b/7b4b63d9f67775e2/pyodide/pycparser-3.12-py3-none-any.whl":"a6691b88ccc8a13a398ab9ecd556aaef73bb85d03377d030eceb4a151962a67b","b/7b4b63d9f67775e2/pyodide/pydantic-2.12.5-py3-none-any.whl":"ca11fb37ed0ec55cc7d77cba6a449044aededc3ee7d6fc285ad6cdeb896106b8","b/7b4b63d9f67775e2/pyodide/pydantic_core-2.41.5-cp314-cp314-pyemscripten_2026_0_wasm32.whl":"01f8c137cab55d648094614dd78792b42935baf9e9bccdda8940025b67436f75","b/7b4b63d9f67775e2/pyodide/pyodide-lock.json":"8c4f6efff81ac9c9a93b823042edec7a24e9af8885683c81c436a5a556c286c8","b/7b4b63d9f67775e2/pyodide/pyodide.asm.mjs":"195bb9922868313d05d256c5060f4eb8bbe2f24794d7710b7744b92cf76c038c","b/7b4b63d9f67775e2/pyodide/pyodide.asm.wasm":"e14d49ceca9b4a0e274ea918f3a898de2d3880b6e5573a6cfe1a2267ecc70329","b/7b4b63d9f67775e2/pyodide/pyodide.mjs":"1bb8cc14f9405aaa7cd4e00c12edd0a8539de9cc026618d6ee5a9663f367dc70","b/7b4b63d9f67775e2/pyodide/python_multipart-0.0.32-py3-none-any.whl":"5fa4e7bf3baef42dc7b7acd1cf44ff8612fa0bfe698164846119d29493bb04f9","b/7b4b63d9f67775e2/pyodide/python_stdlib.zip":"2bd3394a145bfbbe5bbc9d9d6ab9136abbb986c6fef6c142b3a2962227aa5c28","b/7b4b63d9f67775e2/pyodide/sqlalchemy-2.0.59-py3-none-any.whl":"9130bbff038864e1f6ac14bb0c876344316e481d46984f8be283f4ec150944f0","b/7b4b63d9f67775e2/pyodide/starlette-1.3.1-py3-none-any.whl":"f331c19413c5a73c311fa7797ef9dcf8b8e22ba2286819e5b3eb4e066c5d9184","b/7b4b63d9f67775e2/pyodide/typing_extensions-4.16.0-py3-none-any.whl":"c25dd870d7afda4a1958f76264cc4e708553dc8a0936715ba841af8a622d640f","b/7b4b63d9f67775e2/pyodide/typing_inspection-0.4.2-py3-none-any.whl":"2152402de601f44b5574efca7609b71891d2b3527f579676e794853e7bfb4c56","b/7b4b63d9f67775e2/pyodide/tzdata-2026.3-py2.py3-none-any.whl":"410b3baebd363f999b4abc87af545d12490e35a57098b847f9be446b31ce0232","b/7b4b63d9f67775e2/schema_heads.json":"c310fc7a3d32e5d19253ba2c3b2ef8e3e668813fbc51455bf74d2852e20c4396","b/7b4b63d9f67775e2/shell.css":"3f3beb59a3af6fc5a3bf5f91b7b04a2df74541083fd993af8845d00bbde9abc0","b/7b4b63d9f67775e2/shell.js":"490e9acb357d6e5482277b1c984e1d88ea307b92e170191ac04cd07814d9b415","b/7b4b63d9f67775e2/snapshot.json":"9dd2830eeb5a917866fe939199ee01269ac29d53fea46ba5638d0c7135dd7aa2","b/7b4b63d9f67775e2/so/00.so":"4f531f20ac67dbb01a6770a77ccd1a5899cd3d7e4943991e2aa5c148a2f4cb58","b/7b4b63d9f67775e2/so/01.so":"641c1f20c75c5632559bf465f82cb83b83d15fd87920f12113d5499ffde612b4","b/7b4b63d9f67775e2/so/02.so":"547073fefee009e3e8daa0e28d4cd108752cab59392b6a556b3095d5bee3982f","b/7b4b63d9f67775e2/so/03.so":"94477475eb48c67b6b25fd47a7955c1d01479f7971522aff90215bb517be8246","b/7b4b63d9f67775e2/so/so.json":"6664377ef58f15ccd767566a975e54f07bd6f1984b82f8f664dfd35916f5b34d","b/7b4b63d9f67775e2/static/css/chart.css":"a342d907835b954610d778570c96de9491e88f22f41b119ecccbdca1c62682e9","b/7b4b63d9f67775e2/static/css/history.css":"2c72f6e2719a9a906675982b4f74c2037b3f7d15cbabcd2ef9931b4258d4b3db","b/7b4b63d9f67775e2/static/css/holdings.css":"506a13d973edf16159584f488a79748f749fcc5821938e1f6af898cce1a7c826","b/7b4b63d9f67775e2/static/css/home.css":"3413fbf8a2ae225bd8bebc9f48206f110c13c249d37fd27abb24adfe15e1c84c","b/7b4b63d9f67775e2/static/css/layout.css":"8beaccf9cf3f2160d2c8737bbdae0e3a3394a04d8e305982a4160ab16b8e2802","b/7b4b63d9f67775e2/static/css/prompt.css":"1d744744853ec496a3cb88499710141d2dd8d2d62606bb44ca17fc479bb46eb1","b/7b4b63d9f67775e2/static/css/screening.css":"baf0e5350245f834097bb129b936e53db677560a2c5b90d2554246b71e33cc32","b/7b4b63d9f67775e2/static/css/settings.css":"2a8276d1a0f7ce36d214ae2356bf009afee6116af36bc21485efb2773f767d68","b/7b4b63d9f67775e2/static/css/tokens-utilities.css":"d78a4506dc97cf563d05bf241ff2b5b1c18218d2e0e8aa38e6809f01e0235d49","b/7b4b63d9f67775e2/static/css/tokens.css":"a8665f7dfcbf854dddae029ce1f42b14460c42f0c9e1f6c95e9185d4db14aad7","b/7b4b63d9f67775e2/static/css/unlock.css":"9f2f3e61b5f8e492fbd73f562d0d864e2d4f9a30e6c17dbbc2ce557a4f00e935","b/7b4b63d9f67775e2/static/favicon.svg":"58bb00dc74268fd7dbe9b38fe148bb784c2b40f082f4829ed57bf2250f28f658","b/7b4b63d9f67775e2/static/fonts/JetBrainsMono-Bold.woff2":"c503cc5ec5f8b2c7666b7ecda1adf44bd45f2e6579b2eba0fc292150416588a2","b/7b4b63d9f67775e2/static/fonts/JetBrainsMono-Regular.woff2":"a9cb1cd82332b23a47e3a1239d25d13c86d16c4220695e34b243effa999f45f2","b/7b4b63d9f67775e2/static/fonts/OFL-ZenOldMincho.txt":"469d214f9842809659c827b7f2adaf40ec0df6efdd5fe18b7127665c32aafaec","b/7b4b63d9f67775e2/static/fonts/OFL.txt":"30f0c136e3c88e422d0791acd97238870f9054a9729bc34cf2ff0d4ed8cac4ad","b/7b4b63d9f67775e2/static/fonts/ZenOldMincho-Black-subset.woff2":"e8f08bad953a2779d8072dbd0bd631f2e73c1b41b2deca14e711a05d8a57c650","b/7b4b63d9f67775e2/static/js/copy_prompt.js":"7f8ecc2f4ddcdba15343dc2a28ce06082851dcc51ca7ec39d8ffbe52c3176c60","b/7b4b63d9f67775e2/worker.js":"73dc108ce0a13c15d7da6be409c852d3f8a5683b4c248eb2033b2a48edd95e93","index.html":"3e0d69400ee8c690384ee6a03880fcb805cf8e099cc52f4247164f7d2a91520f"};

const CACHE_PREFIX = "app-";
// BUILD_SEQ も名前に入れる。同じ中身を作り直すと build_id は同じで sw.js（BUILD_SEQ）だけ変わるので、
// 名前が同じだと新しい install が、今動いている版のキャッシュを消してから取り直すことになり、
// 途中で失敗すると通信なしで起動できなくなる。古い版のキャッシュは activate で消す
const CACHE_NAME = `${CACHE_PREFIX}${BUILD_ID}-${BUILD_SEQ}`;
const SCOPE = self.registration.scope; // 末尾は "/"。置き場の根が "/" でなくても（Pages のプロジェクトのサイト）合う
const FETCH_CONCURRENCY = 6;

// 置き場の根からの相対パス → 取る URL（キャッシュの鍵にも同じ URL を使う）
function urlForKey(key) {
  return SCOPE + key.split("/").map(encodeURIComponent).join("/");
}

// 要求の URL → FILES の鍵。同じオリジンの、置き場の下で、FILES にあるものだけ。根（/）は index.html
function keyForRequestUrl(requestUrl) {
  let url;
  try {
    url = new URL(requestUrl);
  } catch (error) {
    return null;
  }
  if (url.origin !== new URL(SCOPE).origin) return null;
  const scopePath = new URL(SCOPE).pathname;
  if (!url.pathname.startsWith(scopePath)) return null;
  let key;
  try {
    key = decodeURIComponent(url.pathname.slice(scopePath.length));
  } catch (error) {
    return null;
  }
  if (key === "") key = "index.html";
  return Object.prototype.hasOwnProperty.call(FILES, key) ? key : null;
}

function toHex(buffer) {
  return [...new Uint8Array(buffer)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

async function fetchVerified(cache, key, state) {
  if (state.failed) return;
  const url = urlForKey(key);
  const response = await fetch(url, { cache: "reload" });
  if (!response.ok) throw new Error(`${key} ${response.status}`);
  const buffer = await response.arrayBuffer();
  const digest = toHex(await crypto.subtle.digest("SHA-256", buffer));
  if (digest !== FILES[key]) throw new Error(`${key} の sha256 が一覧と違う`);
  // 保存するのは本文と content-type だけ（wasm の application/wasm・module の text/javascript を保つ）
  const type = response.headers.get("content-type") || "application/octet-stream";
  await cache.put(url, new Response(buffer, { status: 200, headers: { "content-type": type } }));
}

async function cacheAll() {
  await caches.delete(CACHE_NAME); // 前の失敗の残りがあれば捨てる
  const cache = await caches.open(CACHE_NAME);
  const keys = Object.keys(FILES);
  const state = { failed: false };
  let next = 0;
  const run = async () => {
    while (next < keys.length && !state.failed) {
      const key = keys[next];
      next += 1;
      try {
        await fetchVerified(cache, key, state);
      } catch (error) {
        state.failed = true;
        throw error;
      }
    }
  };
  try {
    await Promise.all(Array.from({ length: Math.min(FETCH_CONCURRENCY, keys.length) }, run));
  } catch (error) {
    await caches.delete(CACHE_NAME); // 1 つでも違えば、キャッシュを残さない
    throw error;
  }
}

self.addEventListener("install", (event) => {
  event.waitUntil(cacheAll().then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) =>
        Promise.all(
          names.filter((name) => name.startsWith(CACHE_PREFIX) && name !== CACHE_NAME).map((name) => caches.delete(name)),
        ),
      ),
  );
});

async function fromCache(key, request) {
  const hit = await caches.match(urlForKey(key), { cacheName: CACHE_NAME }); // 無い名前のキャッシュは作らない
  return hit || fetch(request);
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET" || request.headers.has("range")) return;
  const key = keyForRequestUrl(request.url);
  if (key === null) return; // FILES に無いものはキャッシュに入れず、ブラウザの通常の通信に任せる
  event.respondWith(fromCache(key, request));
});

async function offlineReady() {
  if (!(await caches.has(CACHE_NAME))) return false;
  const cache = await caches.open(CACHE_NAME);
  const stored = new Set((await cache.keys()).map((request) => request.url));
  return Object.keys(FILES).every((key) => stored.has(urlForKey(key)));
}

self.addEventListener("message", (event) => {
  const data = event.data;
  if (!data || data.type !== "status") return;
  const target = (event.ports && event.ports[0]) || event.source;
  if (!target) return;
  event.waitUntil(
    offlineReady().then(
      (ready) => target.postMessage({ type: "status", offlineReady: ready, buildId: BUILD_ID }),
      () => target.postMessage({ type: "status", offlineReady: false, buildId: BUILD_ID }),
    ),
  );
});
