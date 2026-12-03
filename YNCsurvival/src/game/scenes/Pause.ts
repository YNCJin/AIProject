import { SCREEN, setupCamera } from '../display';
import { Scene } from 'phaser';

export interface PauseData
{
    onResume: () => void;
}

//  ESC 일시정지 화면 (Game 씬은 멈춰 있음). ESC 또는 클릭으로 계속
export class Pause extends Scene
{
    pauseData: PauseData;

    constructor ()
    {
        super('Pause');
    }

    init (data: PauseData)
    {
        this.pauseData = data;
    }

    create ()
    {
        setupCamera(this);
        const { width, height } = SCREEN;

        this.add.rectangle(0, 0, width, height, 0x04040f, 0.7).setOrigin(0);
        this.add.text(width / 2, height / 2 - 30, '일시정지', {
            fontFamily: 'Arial Black', fontSize: 56, color: '#ffd27a',
            stroke: '#1a1030', strokeThickness: 8
        }).setOrigin(0.5);
        const hint = this.add.text(width / 2, height / 2 + 45, 'ESC 또는 클릭하여 계속', {
            fontFamily: 'Arial, sans-serif', fontSize: 22, color: '#b9b0d6'
        }).setOrigin(0.5);
        this.tweens.add({ targets: hint, alpha: 0.4, duration: 900, yoyo: true, repeat: -1 });

        this.input.keyboard!.once('keydown-ESC', () => this.resume());
        this.input.once('pointerdown', () => this.resume());
    }

    resume ()
    {
        this.scene.stop();
        this.pauseData.onResume();
    }
}
