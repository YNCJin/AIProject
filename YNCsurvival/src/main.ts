//  스타일을 코드에서 불러오면 빌드 때 파일 이름에 버전값이 붙어서, 배포 직후 예전 CSS 가 캐시에서 섞여 쓰이지 않는다
//  (게임 화면 크기를 계산하기 전에 레이아웃이 잡혀 있어야 하므로 반드시 게임보다 먼저 import)
import './style.css';
import StartGame from './game/main';

document.addEventListener('DOMContentLoaded', () => {

    const game = StartGame('game-container');

    //  개발 모드(npm run dev)에서만 브라우저 콘솔에서 window.game 으로 게임 상태 확인 가능
    //  예: game.scene.getScene('Game').stats
    if (import.meta.env.DEV)
    {
        (window as unknown as { game: Phaser.Game }).game = game;
    }

});
