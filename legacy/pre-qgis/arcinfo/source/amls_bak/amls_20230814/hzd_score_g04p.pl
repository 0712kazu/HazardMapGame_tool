$type=g04p;
$inf=sprintf("hzd_%s.dat",$type);
$outf=sprintf("hzd_%s.csv",$type);
open(ID,"hzd_id.dat") || die "Can't open hzd_id.dat\n";
open(OUT,">$outf") || die "Can't open $outf";
while(<ID>){
	s/\s+$//;
	$all_id{$_}=1;
}
close(ID);

if(-e $inf){
	open(IN,"$inf") || die "Can' open $inf\n";
	while(<IN>){
		s/\s+$//;
		@fld=split(/,/,$_);
		$total{$fld[0]}=$total{$fld[0]}+$fld[1];
		$count{$fld[0]}=$count{$fld[0]}+1;
	}
	close(IN);
	foreach $key (sort(keys(%count))){
		$average=$total{$key}/$count{$key};
		if($idj{$average} eq ''){
			$idj{$average}=$key;
		}
		else{
			$idj{$average}=sprintf("%s,%s",$idj{$average},$key);
		}
		$sum=$sum+$average;
	}
	$mae_per=0;
	foreach $ave (sort{$a<=>$b}(keys(%idj))){
		@ids=split(/,/,$idj{$ave});
		$len=@ids;
		for($i=0;$i<$len;$i++){
			$total_ave=$total_ave+$ave;
		}
		for($i=0;$i<$len;$i++){
			$id=$ids[$i];
			$per=$total_ave/$sum;
			$lank{$id}=0;
			if($per > 0){
				$lank{$id}=1;
			}
			if($per > 0.1){
				$lank{$id}=2;
			}
			if($per > 0.3){
				$lank{$id}=3;
			}
			if($per > 0.5){
				$lank{$id}=4;
			}
			if($per > 0.7){
				$lank{$id}=5;
			}
			if($per > 0.9 and $mae_per > 0.7){
				$lank{$id}=6;
			}
			$mae_per=$per;
#			print "$id,$ave,$total_ave,$per,$lank{$id}\n";
		}
	}
}

foreach $key (sort{$a<=>$b}(keys(%all_id))){
	$vvv=$lank{$key}+0;
	print OUT "$key,$vvv\n";
}
